import json
import os.path
import re
from typing import List, Dict

import aiofiles

import init

PROFILE_DATA = {}
NAME_TO_DISPLAY_NAME = {}
NON_IDENTIFIED_NAMES = set()


async def get_profile_json() -> dict:
    global PROFILE_DATA
    if PROFILE_DATA:
        return PROFILE_DATA

    try:
        async with aiofiles.open(os.path.join(init.DATA_DIR, 'profile.json'), 'r') as f:
            profile_data_list = json.loads(await f.read())
            for profile_data in profile_data_list:
                PROFILE_DATA[profile_data['display_name']] = profile_data
    except FileNotFoundError:
        pass
    return PROFILE_DATA


def is_sender_profile(profile_data, name, use_regex=False):
    if not profile_data:
        return False

    if profile_data["display_name"].lower() == name.lower():
        return True

    if use_regex and profile_data.get('name_regex'):
        # Return true if name regex matches name
        pattern = profile_data.get('name_regex')
        # Compile the regex pattern if it's a string, then match
        if isinstance(pattern, str):
            return bool(re.match(pattern, name))
        # If it's already a compiled pattern, use it directly
        return bool(pattern.match(name))

    return False


async def get_user_profile_from_name(name, use_regex=False):
    return next(
        (profile_data for profile_data in (await get_profile_json()).values() if
         is_sender_profile(profile_data, name, use_regex=use_regex)),
        None)


async def get_user_dp(name, use_regex=False):
    global NAME_TO_DISPLAY_NAME
    global NON_IDENTIFIED_NAMES

    display_name = await get_display_name_from_name(name, use_regex=use_regex)
    if not display_name:
        return None

    user_profile = (await get_profile_json()).get(display_name)
    return os.path.join(init.DATA_DIR, f'dp/{user_profile["dp"]}') if user_profile else None


async def get_display_name_from_name(name, use_regex=False):
    global NAME_TO_DISPLAY_NAME
    global NON_IDENTIFIED_NAMES

    if name in NON_IDENTIFIED_NAMES:
        return None

    if name in NAME_TO_DISPLAY_NAME:
        return NAME_TO_DISPLAY_NAME[name]

    user_profile = await get_user_profile_from_name(name, use_regex=use_regex)
    if user_profile:
        NAME_TO_DISPLAY_NAME[name] = user_profile['display_name']

    return NAME_TO_DISPLAY_NAME.get(name)

async def get_regex_from_name(_name):
    user_profile = await get_user_profile_from_name(_name)
    if not user_profile:
        raise ValueError("User not found")
    return user_profile.get('name_regex')

_phone_number_to_name_mapping = {}

async def get_name_from_phone_number(phone_number):
    if not _phone_number_to_name_mapping:
        profile_json = await get_profile_json()
        for name, user_profile in profile_json.items():
            for number in user_profile.get('phone_numbers', []):
                _phone_number_to_name_mapping[number] = name
    return _phone_number_to_name_mapping.get(phone_number)


async def get_all_display_name_regexes_mapping() -> Dict[str, str]:
    profile_json = await get_profile_json()
    return {sender: user_profile.get('name_regex', '') for sender, user_profile in profile_json.items()}


async def get_immich_ids_from_senders(senders: List[str]) -> List[str]:
    profile_json = await get_profile_json()
    immich_ids = []
    for sender in senders:
        if sender not in profile_json:
            continue
        user_profile = profile_json[sender]
        immich_id = user_profile.get('provider_details', {}).get('immich', {}).get('person_id')
        if immich_id:
            immich_ids.append(immich_id)
    return immich_ids


async def get_all_people_imessage_chat_ids_mappings() -> Dict[str, list]:
    profile_json = await get_profile_json()
    chat_identifiers = {}
    for sender, user_profile in profile_json.items():
        chat_identifier: list = user_profile.get('provider_details', {}).get('imessage', {}).get('chat_identifier', [])
        if chat_identifier:
            chat_identifiers[sender] = chat_identifier
    return chat_identifiers


async def get_all_hinge_like_times() -> Dict[str, str]:
    profile_json = await get_profile_json()
    hinge_like_times = {}
    for sender, user_profile in profile_json.items():
        hinge_like_time: str = user_profile.get('provider_details', {}).get('hinge', {}).get('like_time', '')
        if hinge_like_time:
            hinge_like_times[sender] = hinge_like_time
    return hinge_like_times


async def get_all_hinge_match_ids() -> Dict[str, str]:
    profile_json = await get_profile_json()
    hinge_match_ids = {}
    for sender, user_profile in profile_json.items():
        hinge_match_id: str = user_profile.get('provider_details', {}).get('hinge', {}).get('match_id', '')
        if hinge_match_id:
            hinge_match_ids[sender] = hinge_match_id
    return hinge_match_ids
