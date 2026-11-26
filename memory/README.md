# Memory
This is a small Python program to aggregate and output what happened on a particular date chronologically across various
memory providers.

![image](https://github.com/user-attachments/assets/50912aff-e470-498b-a66e-331e6d005d74)

## Usage
[Deprecated] Use the web app instead.
`python main.py --on 27-04-2025 --seek-days 1`

## Supported Memory Providers

## Planned Supported Memory Providers
- Call logs (not exportable in Samsung)
- Splitwise

## Setup
- Git clone the repo
- Set up the dependencies
- The data goes in the data/ folder
- Create a `.env` file with the environment variables
  - `DEBUG='True'` to enable debug mode
### Memory provider setup
#### Diary
The current implementation expects a folder with files containing the year.
The files should be a CSV file with one of the columns as a date field

Add `DIARY_PATH` to the `.env` file and set it to the folder path

#### Instagram
  - Go to this [link](https://accountscenter.instagram.com/info_and_permissions/dyi/?entry_point=deeplink_screen)
  - Select the 
    - Customize information >> Select
      - `Messages` for basic chats
      - (Optional) `Followers and following`: For meta data on followers and following
    - Date Range: All time
    - Format: JSON
    - Media quality: Lower quality (for smaller storage usage)
  - Make a new `data/instagram` subdirectory in the data directory.
  - Make a sub folder `messages` and extract the contents of `messages/inbox` from the downloaded zip here.
    - (Optional) Make a sub folder `followers_and_following` and extract the contents of `connections/followers_and_following` folder from the downloaded zip here.

#### WhatsApp
WhatsApp doesn't allow downloading all the chat data at once. We can get individual chats at once. To get that:
  - Go to `settings > Chats > Chat history > Export chat` in the app.
  - Select an individual chat.
  - Export the individual txt file with or without media.
  - Make a new `whatsapp` subdirectory in the data directory.
  - Create folders here, `android` or `ios` depending on the platform. (WhatsApp for Android and iOS have different export formats)
  - Paste / extract those `WhatsApp Chat with <friend_name>.txt` / Folder with assets there.

#### Immich
If you are using immich image photo and video management solution:
  - Add user `IMMICH_BASE_URL`, `IMMICH_EMAIL`, `IMMICH_PASSWORD` to the .env

#### Google Photos
Google Photos allows 3rd party apps to get access to (only explicitly user chosen) photos via the Photos Picker API.
However there are limitations:
- We have to create session and poll for the status
- Each session can only have at max 2000 images
- Sessions and media urls expire
- Authentication token expires

Steps to setup:
- Go to Google Cloud Console
- Create/select a project. 
- Enable Google Photos Library API. 
- Create OAuth 2.0 credentials:
  - Choose Web application (for Flask integration).
  - Download the credentials.json file. Save it in `data/google_photos/credentials.json`
  - Use `http://localhost:55433/` as Authorized redirect URIs
- Run the following with `create_new_session` as True (to enable fresh selection of pictures) or False (to just fetch from existing sessions)
    - You can also paste session ids in `data/google_photos/index.json` in

```json
{"sessions": {"<session_id>": ""}}
```

```python
import init
import asyncio
from provider.google_photos_provider import GooglePhotosProvider

provider = GooglePhotosProvider()
loop = asyncio.get_event_loop()
print(loop.run_until_complete(provider.setup(create_new_session=False)))
```
- Large files can readily bloat the local assets folder

#### iMessage
We shall be using the unencrypted iMessage database (on mac) to get the messages.
- Connect your iPhone to your Mac using USB 
- Open Finder
- In the left sidebar, click your iPhone under `Locations`
- In the “Backups” section:
  - UNCHECK: Encrypt local backup 
  - If it was checked earlier, macOS will ask for your old password. 
- Click `Apply` and/or `Back Up Now`
- Open the path `~/Library/Application Support/MobileSync/Backup/` in finder
- Rename the file `3d/3d0d7e5fb2ce288813306e4d4636395e047a3d28` as `sms.db`
- Copy the `sms.db` file to the `data/imessage` folder here
- Update the `data/profile.json` file: `provider_details.imessage.chat_identifier` section (example below) and add all the different `chat_identifier` from the `chat` table in `sms.db` (could need some mysql explorer) to label the chats (`IMessageProvider._get_all_chats()` to get all ids)
- Attachments are stored in `Manifest.db`. Copy the same to the `data/imessage` folder (only needed for attachment setup. Not needed for the web app)
- Make appropriate modifications and run `IMessageProvider.get_script_for_attachment()`. This script depends on the files before.
  - This shall give you a script `copy_attachments.sh`
  - Copy this script to mac and run it
    - If `cp` fails with `Operation not permitted`, you may need to give full system access to the terminal
  - Copy the generated attachments folder to the `data/imessage/` folder and merge if already there. iOS might clean it up so keep the older attachments.

#### Google Maps
Google Maps timeline collects data on the device. We can export it using the following steps:
- Google Maps → Profile photo
- Your Timeline
- Triple dots → `Location & privacy settings` → `Export Timeline data`
- Save the file `location-history.json` in `new_data/google_maps`
- Run the following script
```py
async def merge(new_path='new_data/google_maps'):
    from provider.google_maps_merge_helper import GoogleMapsMerge
    google_maps_merger = GoogleMapsMerge(new_path)
    data = await google_maps_merger.merge()
    await google_maps_merger.dump(data, dry_run=False)
```

#### Hinge
Hinge has limited support even through backups. It only support getting user's own messages.
- Open Hinge app and go to settings > Download my data > Download my data button
- Once you receive the downloaded zip, copy the `matches.json` file to `data/hinge`
- Hinge doesn't provide the name of the chat. You can use
  - `provider_details.hinge.like_time` to add a like message timestamp from the dump
  - and `provider_details.hinge.match_id` to map chat messages match_id from the dump

to the chats (as in the example below).

- Put the folders there
  - `chat_message`
  - `match_likes`
  - `match_roses`

#### Uber
We use Personal data copy to get the ride history.
- Go to https://privacy.uber.com/center?show_header=false or Manage Account > Privacy & Data > Privacy Center > `Would you like a copy of your personal data?` Hit `Request`
- Wait a while and download the zip file
- Copy the file `Rider` > `trips_data-0.json` to `data/uber`

#### Github
- Go to https://github.com/settings/personal-access-tokens
- Select `fine-tokens`
- Get the token a name
- Select your github account as `Resource owner`
- Set `Expiration` to `No expiration`
- Select `All repositories` under `Repository access`
- Scroll down to the Permissions section and expand Repository permissions. Locate Contents in the list and change the dropdown selection from No access to Read-only.
- Generate a new token with `repo` scope
- Add the token to the `.env` file as `GITHUB_TOKEN`
- Update the Github username in `GitHubProvider.GITHUB_USERNAME`

#### Airtel
Airtel provides a way to download the call and messages logs. It can be done for the past 6 months. It only has outgoing calls and messages. The incoming calls and messages are not available.
**This data is not accurate about call lengths though**
- Send `EPREBILL <Month_name_in_caps> <email_address>` to 121. For example, `EPREBILL MAY ritikkne@gmail.com`
- You will receive an encrypted pdf file in your email. Download it and save it to `new_data/airtel`
- Assuming the password for all the files is the same and it is added to the `.env` file as `AIRTEL_PASSWORD`
- Run the following script
```py
async def merge(new_path='new_data/airtel'):
    from provider.airtel_merge_helper import AirtelMerge
    airtel_merger = AirtelMerge(new_path)
    data = await airtel_merger.merge()
    await airtel_merger.dump(data, dry_run=True)
```

#### Spotify
- Go to https://www.spotify.com/in-en/account/privacy/
- Hit the `Extended streaming history`
- Wait for the email. Download the zip
- Extract the contents in `data/spotify`


#### Zerodha
- Open Kite >> Console >> Reports >> Tradebook
- Zerodha offers csv of the transactions for an year at a time
- Put the csv files in `data/zerodha`. File name doesn't matter


### Web app setup
- Run `pip install -r requirements.txt`
- `python app.py`
- Go to `http://127.0.0.1:5000`

## Customizations
### User DP
Wanna make the UI for the web app more elegant? Add `profile.json` to the data folder with the structure:
```json
[
  {
    "display_name": "Ritik",
    "name_regex": "(?i)ritik",  // Used to club senders across platform
    "dp": "ritik.jpg" // Used to add a dp to the chats,
    "provider_details": {
      "immich": {
        "person_id": "" // Used to filter immich message by people. Use /api/people to get the person_id
      },
      "imessage": {
        "chat_identifier": [  // Used to filter imessage message by chat_identifier on imessage provider
        ]
      },
      "hinge": {
        "like_time": "2025-08-01 01:01:01",
        "match_id": "match_12",
        "sample_message": "" // Not used right now. This is for future keeping if match_id is not consistently across backups
      }
    }
  }
]
```

### Privacy
We support bunch of privacy settings
- You can hide the messages from certain providers.
  - Set the env variable `ENABLED_PROVIDERS='Whatsapp,Instagram,Google Photos,Hinge,Diary,iMessage,immich'` to a string of comma separated providers.
- You can hide the messages from certain providers for certain duration using `/settings` page

The `MODE` variable can be set to a dropdown (`friends` or `close_friends` for example) to use the respective privacy settings.
This is a session specific value and gets reset to `MODE` value set in the `.env` file

### Changing data root
The default directory for data is `data`. It can be changed by setting the `DATA_DIR` environment variable.