import asyncio
import os
from collections import Counter
from datetime import datetime, timedelta, date
from typing import Dict, List, Tuple, Any

import aiohttp
import httpx

from init import DATA_DIR
from profile import get_immich_ids_from_senders
from provider.base_provider import MemoryProvider, MediaType, Message
from utils import post_with_retries


class ImmichProvider(MemoryProvider):
    NAME = "Immich"

    DATA_PATH = os.path.join(DATA_DIR, 'immich')
    IMMICH_BASE_URL = os.environ.get('IMMICH_BASE_URL')
    SEARCH_PAGE_SIZE = 100

    def __init__(self):
        self.bearer_token = None

    async def get_bearer_token(self) -> Any | None:
        if self.bearer_token:
            return self.bearer_token

        url = f"{self.IMMICH_BASE_URL}/api/auth/login"

        payload = {
            "email": os.environ.get('IMMICH_EMAIL'),
            "password": os.environ.get('IMMICH_PASSWORD')
        }

        response = await post_with_retries(url, payload, headers={}, retries=2, timeout=2)

        if not response or response.status_code != 201:
            print('Immich login failed: ', response.text if response else 'No response')
            self.WORKING = False
            return None

        self.bearer_token = response.json()["accessToken"]
        return self.bearer_token

    async def get_immich_person_summary(self, person_id):
        base_url = self.IMMICH_BASE_URL.rstrip("/")

        headers = {
            'Authorization': f'Bearer {await self.get_bearer_token()}',
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

        timeout = aiohttp.ClientTimeout(total=120)

        async with aiohttp.ClientSession(
                headers=headers,
                timeout=timeout,
        ) as session:

            async def get_json(url, method="GET", **kwargs):
                async with session.request(method, url, **kwargs) as response:
                    response.raise_for_status()
                    return await response.json()

            async def get_person_statistics():
                return await get_json(
                    f"{base_url}/api/people/{person_id}/statistics"
                )

            async def get_video_count():
                data = await get_json(
                    f"{base_url}/api/search/statistics",
                    method="POST",
                    json={
                        "filter": {
                            "personIds": {"any": [person_id]},
                            "type": {"eq": "VIDEO"},
                            "visibility": {"eq": "timeline"},
                        }
                    },
                )
                return data.get("total", 0)

            async def get_photo_history():
                url = f"{base_url}/api/search/metadata"

                body = {
                    "filter": {
                        "personIds": {"any": [person_id]},
                        "type": {"eq": "IMAGE"},
                        "visibility": {"eq": "timeline"},
                    },
                    "size": 1000,
                    "orderBy": {
                        "field": "localDateTime",
                        "direction": "asc",
                    },
                    "withExif": False,
                    "withPeople": False,
                }

                year_counts = Counter()
                first_photo = None
                last_photo = None

                while True:
                    data = await get_json(
                        url,
                        method="POST",
                        json=body,
                    )

                    assets = data.get("assets", {})
                    items = assets.get("items", [])

                    for asset in items:
                        date = asset.get("localDateTime")

                        if not date:
                            continue

                        try:
                            year = datetime.fromisoformat(
                                date.replace("Z", "+00:00")
                            ).year
                        except (ValueError, TypeError):
                            continue

                        year_counts[year] += 1

                        if first_photo is None:
                            first_photo = date

                        last_photo = date

                    next_cursor = assets.get("nextCursor")

                    if not next_cursor:
                        break

                    body["cursor"] = next_cursor

                most_photographed_year = None

                if year_counts:
                    year, count = max(
                        year_counts.items(),
                        key=lambda item: (item[1], item[0]),
                    )

                    most_photographed_year = {
                        "year": year,
                        "count": count,
                    }

                def format_date(date):
                    if not date:
                        return None

                    try:
                        return datetime.fromisoformat(
                            date.replace("Z", "+00:00")
                        ).strftime("%d %b %Y")
                    except (ValueError, TypeError):
                        return date

                return {
                    "first_photo": format_date(first_photo),
                    "last_photo": format_date(last_photo),
                    "most_photographed_year": most_photographed_year,
                }

            # Execute independent API operations concurrently.
            person_stats, video_count, photo_history = await asyncio.gather(
                get_person_statistics(),
                get_video_count(),
                get_photo_history(),
            )

            return {
                "asset_count": person_stats.get("assets", 0),
                "video_count": video_count,
                **photo_history,
            }

    async def get_profile_sections(self, person_profile: dict) -> dict:
        person_id = person_profile.get('provider_details', {}).get('immich', {}).get('person_id', '')
        if not person_id:
            return {}

        if not self.is_working():
            return {}

        stats = await self.get_immich_person_summary(person_id)

        most_photographed = stats["most_photographed_year"]

        most_photographed_value = (
            f'{most_photographed["year"]} '
            f'({most_photographed["count"]:,} photos)'
            if most_photographed else "N/A"
        )

        return {
            "id": "immich",
            "subtitle": "Facial recognition and photo history",
            "icon": "fas fa-images",
            "color": "#ff5722",

            "groups": [
                {
                    "type": "stats",
                    "items": [
                        {
                            "label": "Recognized assets",
                            "value": stats["asset_count"],
                        },
                        {
                            "label": "Videos",
                            "value": stats["video_count"],
                        },
                    ],
                },
                {
                    "type": "details",
                    "items": [
                        {
                            "icon": "fas fa-calendar-plus",
                            "label": "First photo",
                            "value": stats["first_photo"] or "N/A",
                        },
                        {
                            "icon": "far fa-clock",
                            "label": "Latest photo",
                            "value": stats["last_photo"] or "N/A",
                        },
                        {
                            "icon": "fas fa-chart-bar",
                            "label": "Most photographed year",
                            "value": most_photographed_value,
                        },
                        {
                            "icon": "fas fa-fingerprint",
                            "label": "Person ID",
                            "value": person_id,
                            "monospace": True,
                        },
                    ],
                },
            ],
        }

    async def _fetch(self,
                     start_date: date,
                     end_date: date,
                     ignore_groups: bool = False,
                     exclude_system_messages: bool = True,
                     senders: List[str] = None,
                     search_regex: str = None) -> List[Message]:
        results: List[Message] = []

        if search_regex:
            return results

        url = f"{self.IMMICH_BASE_URL}/api/search/metadata"
        page = 1

        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'Authorization': f'Bearer {await self.get_bearer_token()}',
        }

        if not self.is_working():
            return results

        async with httpx.AsyncClient() as client:
            while True:
                payload = {
                    "takenAfter": start_date.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "takenBefore": (end_date + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "order": "asc",
                    "page": page,
                    "size": self.SEARCH_PAGE_SIZE,
                }

                if senders:
                    immich_ids = await get_immich_ids_from_senders(senders)
                    if immich_ids:
                        payload["personIds"] = immich_ids
                    else:
                        return results

                response = await post_with_retries(url, payload, headers, retries=2, timeout=2)

                if not response or response.status_code != 200:
                    print('Fetching failed', response.text if response else 'No response')
                    self.WORKING = False
                    return results

                data = response.json()

                for asset in data.get("assets", {}).get("items", []):
                    # results.append({
                    #     "id": asset["id"],
                    #     "name": asset["originalFileName"],
                    #     "originalPath": asset["originalPath"],
                    #     "originalMimeType": asset["originalMimeType"],
                    #     "fileCreatedAt": asset["fileCreatedAt"],
                    #     "fileModifiedAt": asset["fileModifiedAt"],
                    #     "localDateTime": asset["localDateTime"],
                    #     "updatedAt": asset["updatedAt"],
                    #     "duration": asset["duration"],
                    # })
                    _date = datetime.fromisoformat(asset["localDateTime"]).replace(tzinfo=None)
                    results.append(Message(_datetime=_date,
                                                         media_type=MediaType.NON_TEXT,
                                                         provider=self.NAME,
                                                         context={
                                                             "asset_name": asset["originalFileName"],
                                                             "asset_id": asset["id"],
                                                             "mime_type": 'image/webp',
                                                             "new_tab_url": f'{self.IMMICH_BASE_URL}/photos/{asset["id"]}'
                                                         })
                                                 )
                if data.get("assets", {}).get("nextPage") is None:
                    break

                page = data["assets"]['nextPage']

        return results

    async def get_timeline_bucket(self, size: str = 'DAY') -> Dict:
        url = f"{self.IMMICH_BASE_URL}/api/timeline/buckets?visibility=timeline&withPartners=true&withStacked=true"

        headers = {
            'Authorization': f'Bearer {await self.get_bearer_token()}',
        }

        if not self.is_working():
            return {}

        async with httpx.AsyncClient() as client:
            response = await client.get(url, headers=headers)

        if response.status_code != 200:
            raise Exception(response.text)

        return response.json()

    async def _get_start_end_date(self) -> Tuple[date | None, date | None]:
        timeline_bucket = await self.get_timeline_bucket()
        if not timeline_bucket:
            return None, None

        # This is an approximation
        start_date = datetime.fromisoformat(timeline_bucket[-1]['timeBucket']).replace(tzinfo=None)
        end_date = datetime.fromisoformat(timeline_bucket[0]['timeBucket']).replace(tzinfo=None)
        return start_date.date(), end_date.date()

    async def get_asset(self, asset_id: str) -> List[str] or None:
        url = f"{self.IMMICH_BASE_URL}/api/assets/{asset_id}/thumbnail"

        headers = {
            'Authorization': f'Bearer {await self.get_bearer_token()}',
        }

        if not self.is_working():
            return None, None

        async with httpx.AsyncClient() as client:
            response = await client.get(url, headers=headers)

        if response.status_code != 200:
            raise Exception(response.text)
        # with open("test_image.webp", "wb") as f:
        #     f.write(response.content)
        # print(response.headers['Content-Type']) # Should be 'image/webp' or similar
        return response.content, 'image/webp'
