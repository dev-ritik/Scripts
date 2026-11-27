import asyncio
import mimetypes
import os
import re
from datetime import datetime, date, timezone
from typing import List, Optional, Tuple, Dict, Any

import aiofiles

from configs import MINIMUM_DATE, MAXIMUM_DATE
from init import DATA_DIR
from profile import get_regex_from_name
from provider.base_provider import MemoryProvider, MessageType, MediaType, Message, FormattingType


class WhatsAppProvider(MemoryProvider):
    NAME = "Whatsapp"
    PLATFORM_USERNAME = 'Ritik'

    DATA_PATH = os.path.join(DATA_DIR, 'whatsapp')
    WHATSAPP_ANDROID_FILE_NAME_PREFIX = 'WhatsApp Chat with '
    WHATSAPP_IOS_FOLDER_NAME_PREFIX = 'WhatsApp Chat - '

    ANDROID = 'android'
    IOS = 'ios'

    # Check if the timestamps on backup are same as on the phone or have a timezone lag
    BACKUP_TIMESTAMP_LOCAL = {
        ANDROID: False,
        IOS: True
    }


    @staticmethod
    def clean_message(message):
        return message.strip()

    SUPPORTED_OS = [
        ANDROID,
        IOS
    ]


    # Try multiple date formats
    DATE_FORMATS_ANDROID = [
        "%d/%m/%Y, %H:%M",  # 31/07/2020, 16:10
        "%m/%d/%y, %I:%M %p",  # 10/24/16, 12:18 AM
    ]

    DATE_FORMATS_IOS = [
        "%d/%m/%y, %I:%M:%S %p",  # "26/09/25, 12:28:21 AM"   # contains U+202F narrow no-break space
    ]

    # WhatsApp line start regex: date, time, dash, then message content
    ANDROID_MSG_START_RE = re.compile(r"^(\d{1,2}/\d{1,2}/\d{2,4}, \d{1,2}:\d{2}(?: [APMapm]{2})?) - (.+)$")
    # Example "[26/09/25, 12:28:21 AM] Sasi Kiran: Woahh"
    IOS_MSG_START_RE = re.compile(
        r'^‎?\[(\d{1,2}/\d{1,2}/\d{2,4},\s+\d{1,2}:\d{2}:\d{2}\s*[APMapm]{2})\] (.+)$')
    SENDER_RE = re.compile(r"^([^:]+):\s*(.*)$")

    # Bidi controls pattern: supports LEFT-TO-RIGHT ISOLATE (\u2068) and POP DIRECTIONAL ISOLATE (\u2069)
    # as well as other bidi markers (\u2066, \u2067, \u2068, \u2069, \u200e, \u200f)
    BIDI_CHARS_CLASS = r'\u2066-\u2069\u200e\u200f'

    # Regex to capture syntax and entities in a raw string (used in compile)
    # Group 1 captures standard mentions or unicode-wrapped bidi mentions: e.g. @\u2068Ritik Surname\u2069
    TOKEN_RE = re.compile(
        rf'(@[{BIDI_CHARS_CLASS}][^{BIDI_CHARS_CLASS}@*~_`\n]+[{BIDI_CHARS_CLASS}])|'  # Group 1: Mentions
        r'\*(.*?)\*|'  # Group 2: Bold
        r'_(.*?)_|'  # Group 3: Italic
        r'~(.*?)~|'  # Group 4: Strikethrough
        r'`(.*?)`|'  # Group 5: Inline Code
        r'\[(.*?)\]\((.*?)\)'  # Group 6 & 7: Explicit markdown link text and URL
    )

    @staticmethod
    def detect_formatting(text: str) -> Tuple[str, List[Dict[str, Any]]]:
        """
        Takes a raw WhatsApp message (which has formatting special chars like *, _, ~, ` and mentions)
        and gives back unformatted text and formatting info with correct offsets and lengths.

        Natively supports Unicode bidi mentions (e.g. @\u2068Ritik\u2069) by stripping the hidden
        bidi controls and calculating the clean index shifts seamlessly.
        """
        if not text:
            return "", []

        # Supported WhatsApp delimiters and their entity types
        delimiters = {
            '_': FormattingType.ITALIC.value,
            '*': FormattingType.BOLD.value,
            '~': FormattingType.STRIKETHROUGH.value,
            '`': FormattingType.CODE.value,
        }

        if not any(char in text for char in delimiters) and not '@' in text:
            return text, []

        # Keep track of active formatting spans we are building
        raw_spans = []

        # A stack to match delimiters
        stacks = {char: [] for char in delimiters}

        # Track which characters are formatting delimiters to be stripped
        chars_to_strip = set()

        # 1. Identify Mentions (Bidi-wrapped and normal) in the raw string first
        mention_pattern = re.compile(
            rf'@([{WhatsAppProvider.BIDI_CHARS_CLASS}])[^{WhatsAppProvider.BIDI_CHARS_CLASS}@*~_`\n]+([{WhatsAppProvider.BIDI_CHARS_CLASS}])'
        )

        for m in mention_pattern.finditer(text):
            start_idx, end_idx = m.span()
            # matched_str = m.group(0)

            # Record bidi override chars inside this mention for removal
            for char_pos in range(start_idx, end_idx):
                if text[char_pos] in '\u2066\u2067\u2068\u2069\u200e\u200f':
                    chars_to_strip.add(char_pos)

            # Extract username for resolving if needed
            # clean_mention_str = re.sub(rf'[{WhatsAppProvider.BIDI_CHARS_CLASS}]', '', matched_str)
            # username = clean_mention_str[1:]  # Strip '@'

            # Add raw span entry
            span_entry = {
                "type": "mention",
                "start_raw": start_idx,
                "end_raw": end_idx
            }

            raw_spans.append(span_entry)

        # 2. Match standard typography decorators while avoiding formatting characters
        i = 0
        n = len(text)
        while i < n:
            char = text[i]
            if char in delimiters:
                # Check WhatsApp's spacing & word boundary rules:
                # Can close if there's an open matching tag, preceding char is not space,
                # and succeeding char is a boundary (space, punctuation, or end of string).
                can_close = (
                        len(stacks[char]) > 0 and
                        i > 0 and
                        not text[i - 1].isspace() and
                        (i + 1 == n or text[i + 1].isspace() or text[i + 1] in ".,!?;:()[]{}<>\"'/\\")
                )

                # Can open if succeeding char is not space, and preceding char is a boundary
                can_open = (
                        i + 1 < n and
                        not text[i + 1].isspace() and
                        (i == 0 or text[i - 1].isspace() or text[i - 1] in ".,!?;:()[]{}<>\"'/\\")
                )

                if can_close:
                    start_idx = stacks[char].pop()
                    raw_spans.append({
                        "type": delimiters[char],
                        "start_raw": start_idx,
                        "end_raw": i
                    })
                    # Mark both delimiters for removal
                    chars_to_strip.add(start_idx)
                    chars_to_strip.add(i)
                elif can_open:
                    stacks[char].append(i)

            i += 1

        # 3. Construct the clean string and map raw positions to clean positions
        clean_chars = []
        raw_to_clean = {}

        clean_idx = 0
        for raw_idx in range(n):
            if raw_idx in chars_to_strip:
                # This char is stripped, so it maps to the current clean position
                raw_to_clean[raw_idx] = clean_idx
            else:
                clean_chars.append(text[raw_idx])
                raw_to_clean[raw_idx] = clean_idx
                clean_idx += 1

        # Mapping edge case for trailing bounds mapping
        raw_to_clean[n] = clean_idx

        clean_text = "".join(clean_chars)

        # 4. Translate raw offsets to clean offsets
        entities = []
        for span in raw_spans:
            is_mention = span["type"] == FormattingType.MENTION.value

            # If it's a mention, we preserve the "@" prefix (start_raw is preserved)
            # If it's standard formatting, bounds are exclusive of delimiters (start_raw + 1)
            start_raw = span["start_raw"] if is_mention else span["start_raw"] + 1
            end_raw = span["end_raw"]

            clean_start = raw_to_clean.get(start_raw, 0)
            clean_end = raw_to_clean.get(end_raw, 0)

            length = clean_end - clean_start
            if length > 0:
                entity = {
                    "type": span["type"],
                    "offset": clean_start,
                    "length": length
                }
                if "userId" in span:
                    entity["userId"] = span["userId"]
                entities.append(entity)

        # Sort entities by offset for consistency
        entities.sort(key=lambda x: (x["offset"], -x["length"]))

        return clean_text, entities

    async def get_profile_sections(self, person_profile: dict) -> dict:
        messages = await self.fetch(start_date=MINIMUM_DATE, end_date=MAXIMUM_DATE,
                                    senders=[person_profile.get('display_name')])

        activity_stats = self.get_activity_stats([message.datetime for message in messages])

        return {
            "id": "whatsapp",
            "subtitle": "Chat history and interaction statistics",
            "icon": "fab fa-whatsapp",
            "color": "#25D366",

            "groups": [

                # 1. Overall conversation statistics
                {
                    "type": "stats",
                    "items": [
                        {"label": "Total messages", "value": len(messages)},
                    ]
                },

                # 2. Conversation timeline
                {
                    "type": "details",
                    "items": activity_stats
                },

                # 3. Message types
                {
                    "type": "stats",
                    "items": [
                        {"label": "Plain text messages",
                         "value": sum(1 for message in messages if message.media_type == MediaType.TEXT)},
                        {"label": "Media text messages",
                         "value": sum(1 for message in messages if message.media_type == MediaType.MIXED)},
                        {"label": "Media messages",
                         "value": sum(1 for message in messages if message.media_type == MediaType.NON_TEXT)},
                        # TODO:
                        # {"label": "Images", "value": 1850},
                        # {"label": "Videos", "value": 340},
                    ]
                },

                {
                    "type": "details",
                    "items": [
                        # TODO:
                        # {
                        #     "icon": "fas fa-microphone",
                        #     "label": "Voice messages",
                        #     "value": "425"
                        # },
                        # {
                        #     "icon": "fas fa-file",
                        #     "label": "Documents",
                        #     "value": "86"
                        # },
                        {
                            "icon": "fas fa-map-marker-alt",
                            "label": "Location shares",
                            "value": sum(
                                1 for message in messages if message.context and message.context.get("location")),
                        },
                        {
                            "icon": "fas fa-phone",
                            "label": "Calls made",
                            "value": sum(
                                1 for message in messages if message.context and message.context.get("voice_call")),
                        },
                        # TODO:
                        # {
                        #     "icon": "fas fa-sticky-note",
                        #     "label": "Stickers",
                        #     "value": "210"
                        # },
                        # {
                        #     "icon": "fas fa-poll",
                        #     "label": "Polls",
                        #     "value": "12"
                        # }
                    ]
                },

                # 4. Interaction patterns
                {
                    "type": "stats",
                    "items": [
                        {"label": "Active days", "value": len(set([message.datetime.date() for message in messages]))},
                        # {"label": "Media shared", "value": 2250},
                        # {"label": "Reactions", "value": 840},
                    ]
                },
            ]
        }


    @staticmethod
    def try_parse_date(date_str: str, _os: str) -> Optional[datetime]:
        # Returns datetime in local timezone
        formats = WhatsAppProvider.DATE_FORMATS_IOS if _os == WhatsAppProvider.IOS else WhatsAppProvider.DATE_FORMATS_ANDROID
        for fmt in formats:
            try:
                dt = datetime.strptime(date_str, fmt)
                if WhatsAppProvider.BACKUP_TIMESTAMP_LOCAL[_os]:
                    return dt
                # If the timestamp is in UTC, we need to convert it to local so that it can be compared with other timestamps
                return dt.astimezone(None)

            except ValueError as e:
                continue
        return None

    @staticmethod
    async def parse_android_chat(file_path: str,
                                 start_date: Optional[date] = None,
                                 end_date: Optional[date] = None,
                                 ignore_groups: bool = False,
                                 exclude_system_messages: bool = True,
                                 sender_regexes: List[str] = None,
                                 pattern=None) -> List[Message]:
        chat_entries = []
        _os = WhatsAppProvider.ANDROID

        media_included = not file_path.endswith('.txt')
        file_name_suffix = file_path.split(WhatsAppProvider.WHATSAPP_ANDROID_FILE_NAME_PREFIX)[1]

        if media_included:
            folder_path = file_path
            chat_name = file_name_suffix
            # In the folder, search for the file starting with WHATSAPP_ANDROID_FILE_NAME_PREFIX
            prefixed = [entry for entry in os.listdir(folder_path) if
                        entry.startswith(WhatsAppProvider.WHATSAPP_ANDROID_FILE_NAME_PREFIX)]
            if len(prefixed) != 1:
                print(
                    f"Expected exactly one file starting with {WhatsAppProvider.WHATSAPP_ANDROID_FILE_NAME_PREFIX}, found {len(prefixed)}")
                return []
            chat_file_path = os.path.join(folder_path, prefixed[0])
        else:
            folder_path = ''
            chat_name = file_name_suffix.split('.txt')[0]
            chat_file_path = file_path

        try:
            async with aiofiles.open(chat_file_path, "r", encoding="utf-8") as f:
                lines = await f.readlines()
        except FileNotFoundError:
            print(f"File not found: {chat_file_path}")
            return []

        index_datetime_pairs = []
        for i, line in enumerate(lines):
            match = WhatsAppProvider.ANDROID_MSG_START_RE.match(line)
            if match:
                dt = WhatsAppProvider.try_parse_date(match.group(1), _os)
                if dt:
                    index_datetime_pairs.append((i, dt.date()))

        if not index_datetime_pairs:
            return []  # No valid messages at all

        is_group = len(lines) >= 2 and ('created group' in lines[1].lower() or 'created this group' in lines[1].lower())
        if is_group and ignore_groups:
            return []

        if not is_group and sender_regexes:
            # Skip chat if none of the participants match the provided sender regex patterns in case of DM
            if not MemoryProvider._sender_matched(chat_name, sender_regexes) and not MemoryProvider._sender_matched(
                    WhatsAppProvider.PLATFORM_USERNAME, sender_regexes):
                return []

        # Early exit if the date is out of range
        first_date, last_date = index_datetime_pairs[0][1], index_datetime_pairs[-1][1]
        if start_date and start_date > last_date:
            return []
        elif end_date and end_date < first_date:
            return []

        def binary_search_on_date(target):
            low, high = 0, len(index_datetime_pairs) - 1
            result_index = None
            while low <= high:
                mid = (low + high) // 2
                mid_date = index_datetime_pairs[mid][1]
                if mid_date < target:
                    low = mid + 1
                elif mid_date > target:
                    high = mid - 1
                else:
                    result_index = mid
                    high = mid - 1  # Move to the earliest match
            return result_index

        def binary_search_start_date(target):
            """Find the index of the first message on or after the target date."""
            low, high = 0, len(index_datetime_pairs) - 1
            result_index = None
            while low <= high:
                mid = (low + high) // 2
                mid_date = index_datetime_pairs[mid][1]
                if mid_date < target:
                    low = mid + 1
                else:
                    result_index = mid
                    high = mid - 1
            return result_index

        if start_date:
            first_index = binary_search_start_date(start_date)
        else:
            first_index = 0
        if first_index is None:
            return []  # No relevant messages found

        def _process_buffer():
            if not message_buffer:
                return
            if sender_regexes and (not current_sender or not MemoryProvider._sender_matched(current_sender, sender_regexes)):
                return
            nonlocal is_group
            context = {}
            media_type = MediaType.TEXT
            text = "\n".join(message_buffer).strip()
            if "Messages to this chat and calls are now secured with end-to-end encryption. Tap for more info." in text:
                return
            if media_included and '(file attached)' in text:
                media_file_name = text.split('(file attached)')[0].strip()
                media_file_path = os.path.join(folder_path, media_file_name)
                if os.path.exists(media_file_path):
                    context["asset_name"] = media_file_name
                    context["asset_id"] = WhatsAppProvider.generate_asset_id(_os, chat_name, media_file_name)
                    context["mime_type"] = mimetypes.guess_type(media_file_path)[0]
                    context[
                        "new_tab_url"] = f'/asset/{WhatsAppProvider.NAME}/{WhatsAppProvider.generate_asset_id(_os, chat_name, media_file_name)}'
                text = text.split('(file attached)')[1].strip()
                # TODO: If text has (file attached) in it, the part before that is the file name and the part after is the actual message. Check Darakshan example
                media_type = MediaType.NON_TEXT if not text else MediaType.MIXED
            elif '<Media omitted>' in text:
                text = '<Added media file>'
            elif text == 'null':
                text = '<View once message>'

            if '<This message was edited>' in text:
                context['edited'] = True
                text = text.replace('<This message was edited>', '')

            if 'This message was deleted' in text or 'You deleted this message' in text:
                context['deleted'] = True
                text = ''

            if text == 'live location shared':
                context['location'] = True
                media_type = MediaType.MIXED
                text = ''

            if not text and not context:
                return

            if pattern and pattern.search(text) is None:
                return

            sender = current_sender or MemoryProvider.SYSTEM
            if sender == MemoryProvider.SYSTEM and exclude_system_messages:
                return

            text, formatting = WhatsAppProvider.detect_formatting(text)

            chat_entries.append(
                Message(
                    current_datetime.astimezone(timezone.utc).replace(tzinfo=None),
                    message_type=MessageType.SENT if current_sender == WhatsAppProvider.PLATFORM_USERNAME else MessageType.RECEIVED,
                    media_type=media_type,
                    message=text.strip(),
                    sender=sender,
                    provider=WhatsAppProvider.NAME,
                    chat_name=chat_name,
                    is_group=is_group,
                    context=context,
                    formatting=formatting,
                )
            )

        start_line = index_datetime_pairs[first_index][0]
        chat_lines = lines[start_line:]
        current_datetime = None
        current_sender = None
        message_buffer = []

        for line in chat_lines:
            line = line.strip()
            match = WhatsAppProvider.ANDROID_MSG_START_RE.match(line)
            if match:
                dt = WhatsAppProvider.try_parse_date(match.group(1), _os)
                if start_date and dt.date() < start_date:
                    continue
                elif end_date and dt.date() > end_date:
                    break

                _process_buffer()
                current_datetime = dt
                content = match.group(2)
                sender_match = WhatsAppProvider.SENDER_RE.match(content)
                if sender_match:
                    current_sender, first_line = sender_match.groups()
                else:
                    current_sender = None
                    first_line = content
                message_buffer = [first_line]
            else:
                message_buffer.append(line)

        _process_buffer()

        return chat_entries

    @staticmethod
    async def parse_ios_chat(folder_path: str,
                             start_date: Optional[date] = None,
                             end_date: Optional[date] = None,
                             ignore_groups: bool = False,
                             exclude_system_messages: bool = True,
                             sender_regexes: List[str] = None,
                             pattern=None) -> List[Message]:
        chat_entries = []
        _os = WhatsAppProvider.IOS

        chat_name = folder_path.split(WhatsAppProvider.WHATSAPP_IOS_FOLDER_NAME_PREFIX)[1]

        chat_file_name = '_chat.txt'
        chat_file_path = os.path.join(folder_path, chat_file_name)

        try:
            async with aiofiles.open(chat_file_path, "r", encoding="utf-8") as f:
                lines = await f.readlines()
        except FileNotFoundError:
            return []

        index_datetime_pairs = []
        for i, line in enumerate(lines):
            match = WhatsAppProvider.IOS_MSG_START_RE.match(line)
            if match:
                dt = WhatsAppProvider.try_parse_date(match.group(1), _os=_os)
                if dt:
                    index_datetime_pairs.append((i, dt.date()))

        if not index_datetime_pairs:
            return []  # No valid messages at all

        is_group = len(lines) >= 2 and ('created this' in lines[1].lower() or 'created group' in lines[1].lower())
        if is_group and ignore_groups:
            return []

        if not is_group and sender_regexes:
            # Skip chat if none of the participants match the provided sender regex patterns in case of DM
            if not MemoryProvider._sender_matched(chat_name, sender_regexes) and not MemoryProvider._sender_matched(
                    WhatsAppProvider.PLATFORM_USERNAME, sender_regexes):
                return []

        # Early exit if the date is out of range
        first_date, last_date = index_datetime_pairs[0][1], index_datetime_pairs[-1][1]
        if start_date and start_date > last_date:
            return []
        elif end_date and end_date < first_date:
            return []

        def binary_search_on_date(target):
            low, high = 0, len(index_datetime_pairs) - 1
            result_index = None
            while low <= high:
                mid = (low + high) // 2
                mid_date = index_datetime_pairs[mid][1]
                if mid_date < target:
                    low = mid + 1
                elif mid_date > target:
                    high = mid - 1
                else:
                    result_index = mid
                    high = mid - 1  # Move to the earliest match
            return result_index

        def binary_search_start_date(target):
            """Find the index of the first message on or after the target date."""
            low, high = 0, len(index_datetime_pairs) - 1
            result_index = None
            while low <= high:
                mid = (low + high) // 2
                mid_date = index_datetime_pairs[mid][1]
                if mid_date < target:
                    low = mid + 1
                else:
                    result_index = mid
                    high = mid - 1
            return result_index

        if start_date:
            first_index = binary_search_start_date(start_date)
        else:
            first_index = 0
        if first_index is None:
            return []  # No relevant messages found

        def _process_buffer():
            if not message_buffer:
                return
            if sender_regexes and (
                    not current_sender or not MemoryProvider._sender_matched(current_sender, sender_regexes)):
                return
            nonlocal is_group
            context = {}
            media_type = MediaType.TEXT
            text = "\n".join(message_buffer).strip()
            if "Messages and calls are end-to-end encrypted" in text:
                return
            elif "created this group" in text:
                return
            elif "You were added" in text:
                return
            elif "Disappearing messages now support keeping messages in the chat." in text:
                return
            if '‎<attached: ' in text:
                media_file_name = text.split('‎<attached: ')[1].strip()[:-1]
                media_file_path = os.path.join(folder_path, media_file_name)
                if os.path.exists(media_file_path):
                    context["asset_name"] = media_file_name
                    context["asset_id"] = WhatsAppProvider.generate_asset_id(_os, chat_name, media_file_name)
                    context["mime_type"] = mimetypes.guess_type(media_file_path)[0]
                    context[
                        "new_tab_url"] = f'/asset/{WhatsAppProvider.NAME}/{WhatsAppProvider.generate_asset_id(_os, chat_name, media_file_name)}'
                text = ""  # iOS doesn't give picture captions
                media_type = MediaType.NON_TEXT
            elif '‎image omitted' in text or 'sticker omitted' in text or 'video omitted' in text:
                text = '<Added media file>'
            elif text == 'null':
                # TODO: Verify
                text = '<View once message>'

            if '‎<This message was edited>' in text:
                context['edited'] = True
                text = text.replace('‎<This message was edited>', '')

            if 'This message was deleted' in text:
                context['deleted'] = True
                text = text.replace('This message was deleted', '')

            if text.startswith('‎Voice call, ‎'):
                context['voice_call'] = True
                context['voice_call_duration'] = text.split(', ')[1].strip()
                text = ''

            if not text and not context:
                return

            if pattern and pattern.search(text) is None:
                return

            sender = current_sender or MemoryProvider.SYSTEM
            if sender == MemoryProvider.SYSTEM and exclude_system_messages:
                return

            text, formatting = WhatsAppProvider.detect_formatting(text)

            chat_entries.append(
                Message(
                    current_datetime.astimezone(timezone.utc).replace(tzinfo=None),
                    message_type=MessageType.SENT if current_sender == WhatsAppProvider.PLATFORM_USERNAME else MessageType.RECEIVED,
                    media_type=media_type,
                    message=text.strip(),
                    sender=sender,
                    provider=WhatsAppProvider.NAME,
                    chat_name=chat_name,
                    is_group=is_group,
                    context=context,
                    formatting=formatting
                )
            )

        start_line = index_datetime_pairs[first_index][0]
        chat_lines = lines[start_line:]
        current_datetime = None
        current_sender = None
        message_buffer = []

        for line in chat_lines:
            line = line.strip()
            match = WhatsAppProvider.IOS_MSG_START_RE.match(line)
            if match:
                dt = WhatsAppProvider.try_parse_date(match.group(1), _os)
                if start_date and dt.date() < start_date:
                    continue
                elif end_date and dt.date() > end_date:
                    break

                _process_buffer()
                current_datetime = dt
                content = match.group(2)
                sender_match = WhatsAppProvider.SENDER_RE.match(content)
                if sender_match:
                    current_sender, first_line = sender_match.groups()
                else:
                    current_sender = None
                    first_line = content
                message_buffer = [first_line]
            else:
                message_buffer.append(line)

        _process_buffer()

        return chat_entries

    async def _fetch(self,
                     start_date: date,
                     end_date: date,
                     ignore_groups: bool = False,
                     exclude_system_messages: bool = True,
                     senders: List[str] = None,
                     search_regex: str = None) -> List[Message]:
        sender_regexes = [await get_regex_from_name(sender) for sender in senders] if senders else None

        memories = []
        tasks = []
        pattern = re.compile(search_regex) if search_regex else None
        for _folder in os.listdir(WhatsAppProvider.DATA_PATH):
            if _folder not in self.SUPPORTED_OS:
                continue

            base_path = os.path.join(WhatsAppProvider.DATA_PATH, _folder)
            for found in os.listdir(base_path):
                if _folder == self.ANDROID:
                    if not found.startswith(WhatsAppProvider.WHATSAPP_ANDROID_FILE_NAME_PREFIX):
                        continue

                    tasks.append(self.parse_android_chat(os.path.join(base_path, found),
                                                         start_date=start_date,
                                                         end_date=end_date,
                                                         ignore_groups=ignore_groups,
                                                         exclude_system_messages=exclude_system_messages,
                                                         sender_regexes=sender_regexes,
                                                         pattern=pattern))
                else:
                    if not found.startswith(WhatsAppProvider.WHATSAPP_IOS_FOLDER_NAME_PREFIX):
                        continue

                    tasks.append(self.parse_ios_chat(os.path.join(base_path, found),
                                                     start_date=start_date,
                                                     end_date=end_date,
                                                     ignore_groups=ignore_groups,
                                                     exclude_system_messages=exclude_system_messages,
                                                     sender_regexes=sender_regexes,
                                                     pattern=pattern))

        # Run parsing concurrently
        results = await asyncio.gather(*tasks)

        for chat_list in results:
            memories.extend(chat_list)

        return memories

    @staticmethod
    def generate_asset_id(_os, chat_name, file_name) -> str:
        return f"{_os}___{chat_name}___{file_name}"

    @staticmethod
    def get_user_name_file_name(asset_id: str) -> List[str]:
        return asset_id.split('___')

    async def get_asset(self, asset_id: str) -> Tuple[bytes, str]:
        _os, user_name, file_name = WhatsAppProvider.get_user_name_file_name(asset_id)
        if _os == WhatsAppProvider.IOS:
            media_file_path = os.path.join(WhatsAppProvider.DATA_PATH, _os,
                                           f'{WhatsAppProvider.WHATSAPP_IOS_FOLDER_NAME_PREFIX}{user_name}', file_name)
        else:
            media_file_path = os.path.join(WhatsAppProvider.DATA_PATH, _os,
                                           f'{WhatsAppProvider.WHATSAPP_ANDROID_FILE_NAME_PREFIX}{user_name}',
                                           file_name)
        if not os.path.exists(media_file_path):
            raise FileNotFoundError(f"{media_file_path} does not exist")

        mime_type, _ = mimetypes.guess_type(media_file_path)
        if mime_type is None:
            raise ValueError("Could not determine MIME type")

        async with aiofiles.open(media_file_path, "rb") as media_file:
            media_data = await media_file.read()
        return media_data, mime_type