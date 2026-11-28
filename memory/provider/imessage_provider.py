import json
import mimetypes
import os
import re
import sqlite3
from datetime import datetime, date
from typing import List, Tuple

import aiofiles

from configs import USER, MINIMUM_DATE, MAXIMUM_DATE
from init import DATA_DIR
from profile import get_all_people_imessage_chat_ids_mappings
from provider.base_provider import MemoryProvider, Message, MediaType, MessageType


class IMessageProvider(MemoryProvider):
    NAME = "iMessage"
    PLATFORM_USERNAME = 'Ritik'

    DATA_PATH = os.path.join(DATA_DIR, 'imessage')
    APPLE_EPOCH = datetime(2001, 1, 1)

    # ------------------------------
    # Convert human → Apple timestamp
    # Apple epoch = 2001-01-01
    # iMessage stores nanoseconds → multiply seconds by 1e9
    # ------------------------------
    @staticmethod
    def to_apple_time(_datetime: datetime) -> int:
        delta = (_datetime - IMessageProvider.APPLE_EPOCH).total_seconds()
        return int(delta * 1_000_000_000)  # nanoseconds

    @staticmethod
    def _read_apple_length(blob, offset=73):
        """
        Reads Apple-style variable-length length from a blob starting at offset.
        Returns (length, new_offset)
        Example:
            81 c6 00 -> 198
            81 3b 01 -> 315
        """
        first_byte = blob[offset]
        offset += 1

        if first_byte <= 0x7F:
            # Single-byte length
            return first_byte, offset
        else:
            # Multi-byte length
            num_extra_bytes = first_byte & 0x7F  # lower 7 bits
            length_bytes = blob[offset:offset + num_extra_bytes]
            multiplier_bytes = blob[offset + num_extra_bytes:offset + num_extra_bytes + 1]
            offset += 1  # An extra byte 00 follows
            offset += num_extra_bytes

            multiplier = int.from_bytes(multiplier_bytes)
            length = int.from_bytes(length_bytes)
            length = 256 * multiplier + length
            return length, offset

    @staticmethod
    def _decode_attributed_body(blob):
        if not blob:
            return None
        try:
            if int.from_bytes(blob[22:23]) == 25:
                # This is NSMutableAttributedString. Parsing is different. This is infrequent
                constant_stuff_length = 121
            elif int.from_bytes(blob[22:23]) == 18:
                constant_stuff_length = 73
            else:
                raise Exception("UNKNOWN ATTRIBUTED BODY FORMAT")
            variable_text_length, offset = IMessageProvider._read_apple_length(blob, constant_stuff_length)
            text = blob[offset: offset + variable_text_length]
            if text:
                text = text.decode('utf-8').strip().replace('\ufffc', '').replace('\uFFFC', '')
                return text
            else:
                raise Exception("EMPTY ATTRIBUTED BODY")
        except Exception as e:
            print(e)
            raise e

    @staticmethod
    def _list_to_query_string(lst):
        return f"('{"','".join(lst)}')"

    @staticmethod
    def query_db_db(query, params, db_name='sms.db'):
        conn = sqlite3.connect(f'{IMessageProvider.DATA_PATH}/{db_name}')
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()

        rows = cur.execute(query, params).fetchall()
        conn.close()

        return rows

    @staticmethod
    def query_sms_db(query, params):
        return IMessageProvider.query_db_db(query, params, 'sms.db')

    @staticmethod
    def query_manifest_db(query, params):
        return IMessageProvider.query_db_db(query, params, 'Manifest.db')

    async def get_profile_sections(self, person_profile: dict) -> dict:
        chat_identifier = person_profile.get('provider_details', {}).get('imessage', {}).get('chat_identifier')

        if chat_identifier:
            chat_identifier_section = {
                "type": "tags",
                "label": "Connected identifiers",
                "icon": "fas fa-at",
                "items": chat_identifier
            }
        elif person_profile['display_name'] == USER:
            # User has no chat identifier
            chat_identifier_section = None
        else:
            return {}

        messages = await self.fetch(start_date=MINIMUM_DATE, end_date=MAXIMUM_DATE, senders=[person_profile.get('display_name')])
        activity_stats = self.get_activity_stats([message.datetime for message in messages])

        profile_sections = {
            "id": "imessage",
            "subtitle": "Messaging history",
            "icon": "fab fa-apple",
            "color": "#22c55e",

            "groups": [
                {
                    "type": "stats",
                    "items": [
                        {"label": "Received", "value": len(messages)},
                    ]
                },
                {
                    "type": "details",
                    "items": activity_stats
                },
            ]
        }
        if chat_identifier_section:
            profile_sections['groups'].append(chat_identifier_section)
        return profile_sections

    async def _fetch(self,
                     start_date: date,
                     end_date: date,
                     ignore_groups: bool = False,
                     exclude_system_messages: bool = True,
                     senders: List[str] = None,
                     search_regex: str = None) -> List[Message]:
        messages = []
        get_my_messages = not senders or USER in senders

        start_ns = self.to_apple_time(datetime.combine(start_date, datetime.min.time()))
        end_ns = self.to_apple_time(datetime.combine(end_date, datetime.max.time()))

        all_people_chat_identifiers = await get_all_people_imessage_chat_ids_mappings()

        # You should not treat message.handle_id as the sender identifier for every message.
        # is_from_me = 1: The message was sent by you.
        # is_from_me = 0: The message was received from someone else.

        # Create a reverse mapping of chat_identifier to sender
        all_chat_identifier_sender = {
            chat_id: sender
            for sender, chat_ids in all_people_chat_identifiers.items()
            for chat_id in chat_ids
        }

        if senders:
            target_senders = set(senders)
            target_people_chat_identifiers = {
                k: v for k, v in all_people_chat_identifiers.items() if k in target_senders
            }
            if not target_people_chat_identifiers and not get_my_messages:
                return []
        else:
            target_people_chat_identifiers = all_people_chat_identifiers

        # Create a reverse mapping of chat_identifier to sender
        target_chat_identifier_sender = {
            chat_id: sender
            for sender, chat_ids in target_people_chat_identifiers.items()
            for chat_id in chat_ids
        }

        if len(target_chat_identifier_sender) == 0 and not get_my_messages:
            return []

        query = """
                WITH matching_chats AS (SELECT DISTINCT chj.chat_id
                                        FROM chat_handle_join chj
                                                 JOIN handle h
                                                      ON chj.handle_id = h.ROWID
                                        WHERE h.id IN (SELECT value
                                                       FROM json_each(:participants_json))),

                     attachments AS (SELECT maj.message_id,
                                            json_group_array(
                                                    json_object(
                                                            'attachment_id', a.ROWID,
                                                            'filename', a.filename,
                                                            'mime_type', a.mime_type,
                                                            'original_name', a.transfer_name
                                                    )
                                            ) AS attachments
                                     FROM message_attachment_join maj
                                              JOIN attachment a
                                                   ON maj.attachment_id = a.ROWID
                                     GROUP BY maj.message_id),

                     participants AS (SELECT chj.chat_id,
                                             json_group_array(
                                                 DISTINCT json_object(
                'handle_id', h2.ROWID,
                'identifier', h2.id
            )
        ) AS participants
                                      FROM chat_handle_join chj
                                               JOIN handle h2
                                                    ON chj.handle_id = h2.ROWID
                                      GROUP BY chj.chat_id)

                SELECT m.ROWID          AS message_id,
                       m.text           AS message_text,
                       m.attributedBody AS attributed_body,
                       m.handle_id,
                       h.id             AS handle_identifier,
                       m.date,
                       m.guid,
                       m.account,
                       c.chat_identifier,

                       (c.style = 43)   AS is_group_chat,
                       c.display_name   AS room_name,

                       datetime(
                               m.date / 1000000000 + strftime('%s', '2001-01-01'),
                               'unixepoch'
                       ) AS timestamp,

    m.is_from_me,
    m.service,
    m.cache_has_attachments,

    COALESCE(att.attachments, '[]') AS attachments,
    COALESCE(p.participants, '[]') AS participants

                FROM message m
                    JOIN chat_message_join cmj
                ON m.ROWID = cmj.message_id
                    JOIN chat c
                    ON cmj.chat_id = c.ROWID
                    LEFT JOIN handle h
                    ON m.handle_id = h.ROWID
                    LEFT JOIN attachments att
                    ON m.ROWID = att.message_id
                    LEFT JOIN participants p
                    ON c.ROWID = p.chat_id

                WHERE
                    m.date BETWEEN :start_ns
                  AND :end_ns

                  AND (
                    c.ROWID IN (SELECT chat_id FROM matching_chats)

                   OR (
                    :include_all_sent = 1
                  AND m.is_from_me = 1
                    )
                    )

                ORDER BY m.date ASC;

                """

        params = {
            "participants_json": json.dumps(list(target_chat_identifier_sender.keys())),
            "include_all_sent": get_my_messages,
            "start_ns": start_ns,
            "end_ns": end_ns,
        }

        rows = IMessageProvider.query_sms_db(query, params)

        pattern = re.compile(search_regex) if search_regex else None

        def _get_group_chat_name_from_participants(participants):
            names = []

            for participant in participants:
                name = all_chat_identifier_sender.get(participant["identifier"]) or participant["identifier"]
                names.append(name)
            names.append(USER)

            return " and ".join(names)

        for row in rows:
            if row["is_group_chat"] == 1 and ignore_groups:
                continue
            text = row["message_text"] or IMessageProvider._decode_attributed_body(row["attributed_body"])
            _dt = datetime.strptime(row["timestamp"], "%Y-%m-%d %H:%M:%S")
            if row["is_from_me"] == 1:
                if not get_my_messages:
                    # handle_identifier can be wrong in sender's case
                    continue
                message_type = MessageType.SENT
                sender_name = USER
            else:
                sender_id = row["handle_identifier"]
                sender_name = target_chat_identifier_sender.get(sender_id)
                if not sender_name:
                    continue
                message_type = MessageType.RECEIVED

            chat_name = sender_name if row['is_group_chat'] == 0 else row[
                                                                          "room_name"] or _get_group_chat_name_from_participants(
                json.loads(row["participants"]))

            # print("Has Attachments:", row["cache_has_attachments"])
            # TODO: Add support for multiple images per message
            contexts = []
            for a in json.loads(row["attachments"]):
                if not a:
                    continue
                parsable_asset_id = IMessageProvider.get_serialized_asset_path(
                    a["filename"].replace("~/Library/SMS/Attachments/", "").replace("~/Library/SMS/StickerCache/", ""))
                contexts.append({
                    "asset_id": parsable_asset_id,
                    "mime_type": a["mime_type"] or mimetypes.guess_type(parsable_asset_id)[0] or 'image/jpeg',
                    "new_tab_url": f'/asset/{IMessageProvider.NAME}/{parsable_asset_id}'
                })
            if not text and not contexts:
                # TODO: Add support for emoji reactions
                continue
            if text == '�':
                # TODO: Verify if this mean anything other than location
                contexts = contexts if contexts else [{}]
                for context in contexts:
                    context['location'] = True
                text = ''
            if not sender_name:
                continue

            if pattern and text and pattern.search(text) is None:
                continue

            contexts = contexts if contexts else [None]
            for context in contexts:
                messages.append(
                    Message(
                        _dt,
                        message_type,
                        text,
                        sender=sender_name,
                        provider=IMessageProvider.NAME,
                        chat_name=chat_name,
                        media_type=MediaType.TEXT if not context else MediaType.MIXED,
                        context=context,
                        is_group=row["is_group_chat"]
                    )
                )

        return messages

    @staticmethod
    def _get_all_chats(ignore_companies=True, imessage_only=False):
        imessage_where_clause = "WHERE service_name = 'iMessage'" if imessage_only else ''
        query = f"SELECT ROWID, chat_identifier from chat {imessage_where_clause}"
        rows = IMessageProvider.query_sms_db(query, ())
        chat_identifiers = []
        for row in rows:
            chat_identifier = row['chat_identifier']
            if ignore_companies:
                if len(chat_identifier) > 2 and chat_identifier[2] == '-':
                    continue
                if chat_identifier[-4:] == 'goog':
                    continue
            chat_identifiers.append(chat_identifier)
            print(row['ROWID'], row['chat_identifier'])
        return chat_identifiers

    async def _get_start_end_date(self) -> Tuple[date | None, date | None]:
        people_chat_identifiers = await get_all_people_imessage_chat_ids_mappings()

        # Create a reverse mapping of chat_identifier to sender
        all_chat_identifiers = []
        for sender, chat_identifiers in people_chat_identifiers.items():
            all_chat_identifiers.extend(chat_identifiers)

        if len(all_chat_identifiers) == 0:
            return None, None

        chat_identifiers = IMessageProvider._list_to_query_string(all_chat_identifiers)

        query = f"""
                SELECT MIN(timestamp) AS min_timestamp,
                       MAX(timestamp) AS max_timestamp
                FROM (SELECT datetime(
                                     m.date / 1000000000 + strftime('%s', '2001-01-01'),
                                     'unixepoch'
                             ) AS timestamp
                      FROM message m
                          JOIN chat_message_join cmj
                      ON cmj.message_id = m.ROWID
                          JOIN chat c ON c.ROWID = cmj.chat_id
                      WHERE c.chat_identifier IN {chat_identifiers});
                """

        rows = IMessageProvider.query_sms_db(query, ())
        if not rows or not len(rows) == 1:
            return None, None
        row = rows[0]
        min_timestamp = row['min_timestamp']
        max_timestamp = row['max_timestamp']
        if min_timestamp and max_timestamp:
            min_date = datetime.strptime(min_timestamp, "%Y-%m-%d %H:%M:%S")
            max_date = datetime.strptime(max_timestamp, "%Y-%m-%d %H:%M:%S")
            return min_date.date(), max_date.date()
        return None, None

    @staticmethod
    def get_serialized_asset_path(asset_path) -> str:
        return asset_path.strip().replace('/', '___').replace(' ', '---')

    @staticmethod
    def get_deserialized_asset_path(serialized_asset_path: str) -> str:
        return serialized_asset_path.strip().replace('___', '/').replace('---', ' ')

    @staticmethod
    async def get_script_for_attachment():
        """
        Given a list of chat_identifiers, extract attachment relative paths,
        map them to fileIDs from the iPhone Manifest.db,
        and generate a copy script to pull attachments into ./attachments/

        Note: If cp fails with `Operation not permitted`, you may need to give full system access to the terminal
        """

        people_chat_identifiers = await get_all_people_imessage_chat_ids_mappings()
        BACKUP_ROOT_FOLDER = "00008140-000C482014D1801C"  # Configure

        # Create a reverse mapping of chat_identifier to sender
        all_chat_identifiers = []
        for sender, chat_identifiers in people_chat_identifiers.items():
            all_chat_identifiers.extend(chat_identifiers)

        if len(all_chat_identifiers) == 0:
            return

        # -----------------------------
        # 1. FETCH RELATIVE PATHS FROM sms.db
        # -----------------------------
        query = f"""
            SELECT a.filename AS rel_path
            FROM message m
            JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
            JOIN chat c2 ON cmj.chat_id = c2.ROWID
            JOIN message_attachment_join maj ON maj.message_id = m.ROWID
            JOIN attachment a ON a.ROWID = maj.attachment_id
            WHERE c2.chat_identifier IN {IMessageProvider._list_to_query_string(all_chat_identifiers)}
            """

        rel_paths = {row["rel_path"] for row in IMessageProvider.query_sms_db(query, ())}
        rel_paths = {p[2:] if p.startswith("~/") else p for p in rel_paths}

        # -----------------------------
        # 2. MAP RELATIVE PATH → fileID FROM Manifest.db
        # -----------------------------
        query2 = f"""
            SELECT fileID, relativePath
            FROM Files
            WHERE relativePath IN {IMessageProvider._list_to_query_string(rel_paths)}
            """

        rows = IMessageProvider.query_manifest_db(query2, ())

        mapping = {row["relativePath"]: row["fileID"] for row in rows}

        # -----------------------------
        # 3. WRITE SHELL SCRIPT
        # -----------------------------
        output_shell = "copy_attachments.sh"
        with open(output_shell, "w") as f:
            f.write("#!/bin/bash\n\n")
            f.write("mkdir -p attachments\n\n")

            for rel, fid in mapping.items():
                subdir = fid[:2]
                src = os.path.join(f"~/Library/Application\\ Support/MobileSync/Backup/{BACKUP_ROOT_FOLDER}", subdir,
                                   fid)
                dst_rel = rel.replace("Library/SMS/Attachments/", "").replace("Library/SMS/StickerCache/", "")
                dst_rel_serialized = IMessageProvider.get_serialized_asset_path(dst_rel)
                dst = f"attachments/{dst_rel_serialized}"
                f.write(f'cp {src} "{dst}"\n\n')

        print(f"Generated {output_shell}")
        print(f"Found {len(mapping)} attachments")

    async def get_asset(self, asset_id: str) -> List[str] or None:
        media_file_path = f'{self.DATA_PATH}/attachments/{asset_id}'
        if not os.path.exists(media_file_path):
            raise FileNotFoundError(f"{media_file_path} does not exist")

        mime_type, _ = mimetypes.guess_type(media_file_path)
        if mime_type is None:
            if asset_id.endswith(".pluginPayloadAttachment"):
                # Cannot find mime type for pluginPayloadAttachment files so lets assume it to be jpeg
                mime_type = "image/jpeg"
            else:
                raise ValueError("Could not determine MIME type")

        if mime_type in ("image/heic", "image/heif"):
            return await self._convert_heic_to_jpeg(media_file_path)

        async with aiofiles.open(media_file_path, "rb") as media_file:
            media_data = await media_file.read()
        return media_data, mime_type
