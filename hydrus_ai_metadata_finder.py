
import argparse, html, io, json, os, requests, sqlite3, time, urllib.parse
from contextlib import closing
from PIL import Image, ImageFile
from PIL.ExifTags import TAGS, GPSTAGS, IFD

# some files give errors, try loading as truncated
# example hash: b96e49a2e2be93c37bca5d3ce524f7da3e907c31b2601f3f4bdae379c6a28ea0
ImageFile.LOAD_TRUNCATED_IMAGES = True

# some files can be decompression bombs (have way to many pixels)
# example: 053addabd36e5006d03850d817b9bacb363c79fc2cd7479448043b27e4c300ae (has 212438016 pixels, exceeds default limit of 178956970)
Image.MAX_IMAGE_PIXELS = 300000000

AI_GENERATED = "meta:ai generated"
AI_GENERATION_METADATA = 'meta:ai generation metadata'

AI_PROMPT = 'meta:ai prompt'
AI_PROMT_EXIF_TAG = 'meta:ai prompt in exif tag'
AI_PROMPT_EXIF_COMMENT = 'meta:ai prompt in exif comment'
AI_PROMPT_EMBEDDED_TAG = 'meta:ai prompt in embedded tag'
AI_PROMPT_EMBEDDED_COMMENT = 'meta:ai prompt in embedded comment'

AI_METADATA_EXIF_WORKFLOW = 'meta:ai exif workflow'
AI_METADATA_EXIF_NOVELAI_WORKFLOW = 'meta:ai exif novelai workflow'
AI_METADATA_EMBEDDED_WORKFLOW_TAG = 'meta:ai embedded workflow'
AI_METADATA_EMBEDDED_COMFYUI_WORKFLOW_TAG = 'meta:ai embedded comfyui workflow'
AI_METADATA_EMBEDDED_NOVELAI_WORKFLOW_TAG = 'meta:ai embedded novelai workflow'
AI_METADATA_EMBEDDED_MOBIANSAI_WORKFLOW_TAG = 'meta:ai embedded mobiansai workflow'

AI_PROMPT_XMP_TAG = 'meta:ai prompt in xmp tag'
AI_METADATA_XMP_WORKFLOW = 'meta:ai xmp workflow'

def decode_string(text: str | bytes) -> str:
    if type(text) is str:
        return text
    elif type(text) is bytes:
        if text.startswith(b'UNICODE\x00'):
            # Unicode encoding (UTF-16BE): skip the first 8 bytes and decode as utf-16be
            return text[8:].decode('utf-16be')
        elif text.startswith(b'ASCII\x00\x00\x00'):
            # ASCII encoding: skip the first 8 bytes
            # Encountered a few files that could not be decoded, so a try-except is required
            try:
                return text[8:].decode('ascii')
            except Exception:
                return str(text)
        else:
            try:
                return text.decode()
            except Exception:
                return str(text)

    return str(text)

# thanks to GreatVovan
# https://stackoverflow.com/questions/4764932/in-python-how-do-i-read-the-exif-data-for-an-image
def process_exif(image: Image.Image, ai_tags: set) -> bool:
    try:
        exif = image.getexif()
    except Exception:
        return False
        
    #print('>>>>>>>>>>>>>>>>>>', 'Base tags', '<<<<<<<<<<<<<<<<<<<<')
    for k, v in exif.items():
        tag = TAGS.get(k, k)

        if tag == "ImageDescription":
            if check_string_for_prompt(v):
                ai_tags.add(AI_PROMT_EXIF_TAG)
        elif tag == "Software":
            if decode_string(v).lower() == 'novelai':
                ai_tags.add(AI_METADATA_EXIF_WORKFLOW)
                ai_tags.add(AI_METADATA_EXIF_NOVELAI_WORKFLOW)

    for ifd_id in IFD:
        #print('>>>>>>>>>', ifd_id.name, '<<<<<<<<<<')
        try:
            ifd = exif.get_ifd(ifd_id)

            if ifd_id == IFD.GPSInfo:
                resolve = GPSTAGS
            else:
                resolve = TAGS

            for k, v in ifd.items():
                tag = resolve.get(k, k)
                #print(tag)
                if tag == "UserComment":
                    decoded_comment = decode_string(v)
                    if check_string_for_prompt(decoded_comment):
                        ai_tags.add(AI_PROMPT_EXIF_COMMENT)
        except KeyError:
            pass
        except TypeError:
            pass
    
    return True

def process_embedded(image: Image.Image, ai_tags: set):
    metadata = image.info

    if 'Comment' in metadata:
        if check_string_for_prompt(metadata['Comment']):
            ai_tags.add(AI_PROMPT_EMBEDDED_COMMENT)

    if 'comment' in metadata:
        decoded_comment = decode_string(metadata['comment'])
        if check_string_for_prompt(decoded_comment):
            ai_tags.add(AI_PROMPT_EMBEDDED_COMMENT)
    
    if 'Description' in metadata:
        decoded_comment = decode_string(metadata['Description'])
        if check_string_for_prompt(decoded_comment):
            ai_tags.add(AI_PROMPT_EMBEDDED_TAG)
    
    if 'parameters' in metadata:
        decoded_comment = decode_string(metadata['parameters'])
        if check_string_for_prompt(decoded_comment):
            ai_tags.add(AI_PROMPT_EMBEDDED_TAG)
    
    if 'prompt' in metadata:
        if check_string_for_prompt(metadata['prompt']):
            ai_tags.add(AI_PROMPT_EMBEDDED_TAG)
        elif 'cfg' in metadata:
            ai_tags.add(AI_PROMPT_EMBEDDED_TAG)
    
    # seems not to be ComfyUI's workflow: https://www.reddit.com/r/comfyui/comments/1jkomry/help_workflow_does_not_show_up_after_importing/
    if 'generation_data' in metadata:
        if check_string_for_prompt(metadata['generation_data']):
            ai_tags.add(AI_METADATA_EMBEDDED_WORKFLOW_TAG)
    
    if 'workflow' in metadata:
        if 'prompt' in metadata:
            if check_string_for_prompt(metadata['prompt']):
                ai_tags.add(AI_METADATA_EMBEDDED_WORKFLOW_TAG)
                if '"nodes":' in metadata['workflow'].lower():
                    ai_tags.add(AI_METADATA_EMBEDDED_COMFYUI_WORKFLOW_TAG)
        # some files have workflow, but no promt. example hash: 483b90c856e822a458ccdf500097ad485e6911b36b2b0545d02b0efccea57c21
        elif check_string_for_prompt(metadata['workflow']):
            ai_tags.add(AI_METADATA_EMBEDDED_WORKFLOW_TAG)
    
    if 'Software' in metadata:
        if decode_string(metadata['Software']).lower() == 'novelai':
            ai_tags.add(AI_METADATA_EMBEDDED_WORKFLOW_TAG)
            ai_tags.add(AI_METADATA_EMBEDDED_NOVELAI_WORKFLOW_TAG)
    
    if 'Disclaimer' in metadata:
        if 'mobians.ai' in decode_string(metadata['Disclaimer']).lower():
            ai_tags.add(AI_METADATA_EMBEDDED_WORKFLOW_TAG)
            ai_tags.add(AI_METADATA_EMBEDDED_MOBIANSAI_WORKFLOW_TAG)

def process_xmp(image: Image.Image, ai_tags: set):
    metadata = image.info
    xmp_parts = [
    decode_string(metadata[k])
        for k in ('XML:com.adobe.xmp', 'xmp')
        if k in metadata
    ]
    if not xmp_parts:
        return
    unescaped_xmp = html.unescape("\n".join(xmp_parts))

    if check_string_for_prompt(unescaped_xmp):
        ai_tags.add(AI_PROMPT_XMP_TAG)

    lower_xmp = unescaped_xmp.lower()
    if any(marker in lower_xmp for marker in ['comfyui', 'novelai', 'stable diffusion', 'automatic1111', 'c2pa']):
        ai_tags.add(AI_METADATA_XMP_WORKFLOW)

def check_string_for_prompt(text: str) -> bool:
    text = text.lower()
    #"remix_data": is not ai generation metadata
    checks = ['"cfg"', 'cfg scale', 'cfg rescale', 'cfg_scale', 'cfg_rescale', '"prompt":', 'prompt:', 'safetensors',
              'vae decode', 'vaedecode', '{{', '{realistic}', "lora model", "clipskip"]
    for each in checks:
        if each in text:
            return True
        
    return False

def process_image(image_data: bytes) -> tuple[str, ...]:
    try:
        image = Image.open(io.BytesIO(image_data))
    except Exception as e:
        print(f"ERROR: Could not open image: {e}")
        return ()
    
    tags = set()

    if image.format in ('JPEG', 'PNG', 'WEBP'):
        if not process_exif(image, tags):
            print("ERROR: Couldn't get EXIF data, probably malformed.")
        
        process_embedded(image, tags)
        process_xmp(image, tags)
    
    for each in tags:
        if 'prompt' in each:
            tags.add(AI_PROMPT)
            break
    
    if len(tags) > 0:
        tags.add(AI_GENERATION_METADATA)
        tags.add(AI_GENERATED)
    
    return tuple(tags)
    
def run_tests():
    if not os.path.exists('tests'):
        os.mkdir('tests')
        return
    
    files = os.listdir('tests')
    for each in files:
        file = open('tests/' + each, 'rb')
        data = file.read()
        file.close()
        print("File: " + each)
        tags = process_image(data)
        for each_tag in tags:
            print(each_tag)
        print("\n")

def setup_db(conn: sqlite3.Connection) -> sqlite3.Cursor:
    cursor = conn.cursor()
    cursor.execute('''
CREATE TABLE IF NOT EXISTS hashes (
    hash TEXT PRIMARY KEY
)
''')
    return cursor

def send_tags_to_hydrus(session: requests.Session, hydrus_url: str, hash: str, tags: tuple[str, ...], service_key: str) -> bool:
    data = { "hash": hash, "service_keys_to_tags": { service_key: list(tags) } }
    url = hydrus_url + '/add_tags/add_tags'
    response = session.post(url, json=data)
    return response.status_code == 200

def get_service_keys(session: requests.Session, hydrus_url: str, tag_domain: str) -> str:
    url = hydrus_url + '/get_services'
    try:
        response = session.get(url)
    except Exception:
        print("Error: Could not connect to Hydrus. Make sure it is running.")
        return ''
    
    service_keys = response.json().get('local_tags', [])
    for service in service_keys:
        if service['name'] == tag_domain:
            return service['service_key']
    
    return ''

def check_options(hydrus_url, hydrus_api_key, tag_domain, search_tags):
    if hydrus_url == '':
        print("ERROR: You did not provide url to your Hydrus instance")
        return False
    
    if hydrus_api_key == '':
        print("ERROR: You did not provide API key for your Hydrus instance")
        return False

    if tag_domain == '':
        print("ERROR: You did not provide tag domain name where resulting tags will be written to")
        return False
    
    if search_tags == '':
        print("ERROR: You did not provide tags to search images for")
        return False
    
    return True

def run_hydrus(hydrus_url, hydrus_api_key, tag_domain, search_tags, verbose: bool = False):
    if not check_options(hydrus_url, hydrus_api_key, tag_domain, search_tags):
        return
    
    with requests.Session() as session:
        session.headers.update({'Hydrus-Client-API-Access-Key': hydrus_api_key})

        service_key = get_service_keys(session, hydrus_url, tag_domain)
        if service_key == '':
            print("Error: Could not get service_key. Aborting.")
            return
        
        if not os.path.exists('db'):
            os.mkdir('db')
            time.sleep(0.1)

        with (
            closing(sqlite3.connect('db/processed_database.db')) as processed_conn,
            closing(sqlite3.connect('db/ignored_database.db')) as ignored_conn,
        ):
            processed_cursor = setup_db(processed_conn)
            ignored_cursor = setup_db(ignored_conn)

            splitted = search_tags.split(',')
            tags = '", "'.join(splitted)

            url = hydrus_url + '/get_files/search_files?tags='
            tags_string = '["' + tags + '", "system:no duration", "system:filetype = image/jpg, image/png, image/webp"]'
            query_string = urllib.parse.quote(tags_string)
            url = url + query_string + "&return_hashes=true&return_file_ids=false"

            print("Getting hashes...")
            response = session.get(url)
            hashes = set(response.json()['hashes'])

            if len(hashes) == 0:
                print("Found no useable hashes.")
                return

            print(f"Found {len(hashes)} hashes usable for processing.")
            
            # SKIP ALREADY KNOWN HASHES
            ignored_cursor.execute("SELECT hash FROM hashes")
            ignored_set = set(item[0] for item in ignored_cursor.fetchall())

            processed_cursor.execute("SELECT hash FROM hashes")
            processed_set = set(item[0] for item in processed_cursor.fetchall())

            hashes = tuple(hashes - ignored_set - processed_set)

            if len(hashes) == 0:
                print("Found no useable hashes after filtering.")
                return

            print(f"Found: {len(hashes)} hashes after filtering.")

            print("Checking files for AI metadata...")
            download_url = hydrus_url + "/get_files/file?hash="

            BATCH_SIZE = 500
            hash_count = len(hashes)
            scanned_count = 0
            tagged_count = 0
            start_time = time.perf_counter()

            try:
                for i in range(hash_count):
                    if (i + 1) % BATCH_SIZE == 0 or i == 0:
                        print(f'\rProgress: {i + 1}/{hash_count} (updating every {BATCH_SIZE}) (tagged: {tagged_count})...', end='', flush=True)

                    time.sleep(0.002)

                    response = session.get(download_url + hashes[i])
                    tags = process_image(response.content)
                    if len(tags) > 0:
                        if send_tags_to_hydrus(session, hydrus_url, hashes[i], tags, service_key):
                            processed_cursor.execute("INSERT OR IGNORE INTO hashes (hash) VALUES (?)", (hashes[i],))
                            tagged_count += 1
                            if verbose:
                                print(f'\n[{i + 1}/{hash_count}] (tagged: {tagged_count}) {hashes[i]}')
                                for each in tags:
                                    print('  ' + each)
                        else:
                            print("\nERROR: couldn't add tags to Hydrus! Check that your Hydrus API key is allowing to add tags.")
                            break
                    else:
                        ignored_cursor.execute("INSERT OR IGNORE INTO hashes (hash) VALUES (?)", (hashes[i],))

                    scanned_count += 1

                    if (i + 1) % BATCH_SIZE == 0:
                        processed_conn.commit()
                        ignored_conn.commit()
            except KeyboardInterrupt:
                print("\nInterrupted by user. Saving progress...")
            finally:
                processed_conn.commit()
                ignored_conn.commit()

                elapsed = time.perf_counter() - start_time
                mins, secs = divmod(elapsed, 60)
                print(f"\nSummary: scanned {scanned_count}/{hash_count} files, tagged {tagged_count} AI images in {int(mins)}m {secs:.1f}s.")

    print("All processing is done.")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument( "-H", "--hydrus-url", action="store",
                         help="url to your open Hydrus instance",
                         type=str, default="" )
    parser.add_argument( "-k", "--hydrus-api-key", action="store",
                         help="api key for your Hydrus instance",
                         type=str, default="" )
    parser.add_argument( "-T", "--tag-domain", action="store",
                         help="name of tags domain you wish to add tags to (typically 'my tags' or 'downloader tags')",
                         type=str, default="" )
    parser.add_argument( "-t", "--tags", action="store",
                         help="tags used to search for ai generated images, separated by ','",
                         type=str, default="" )
    parser.add_argument( "-v", "--verbose", action="store_true",
                         help="print each matched hash and its applied tags" )
    parser.add_argument( "-r", "--run-tests", action="store_true",
                         help="run tests instead of application" )
    args = parser.parse_args()

    if args.run_tests:
        run_tests()
    else:
        run_hydrus(args.hydrus_url, args.hydrus_api_key, args.tag_domain, args.tags, args.verbose)

if __name__ == "__main__":
    main()
