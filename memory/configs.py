# This file has all the customizations for setups
import os
from datetime import datetime
from zoneinfo import ZoneInfo

USER = "Ritik"
LOCAL_TZ = ZoneInfo("Asia/Kolkata")
MINIMUM_DATE = datetime(2000, 1, 1).date()
MAXIMUM_DATE = datetime(2050, 1, 1).date()

def get_available_providers() -> list:
    from provider.diary_provider import DiaryProvider
    from provider.google_photos_provider import GooglePhotosProvider
    from provider.immich_provider import ImmichProvider
    from provider.instagram_provider import InstagramProvider
    from provider.whatsapp_provider import WhatsAppProvider
    from provider.imessage_provider import IMessageProvider
    from provider.hinge_provider import HingeProvider
    from provider.google_maps_provider import GoogleMapsProvider
    from provider.uber_provider import UberProvider
    from provider.github_provider import GitHubProvider
    from provider.airtel_provider import AirtelProvider
    from provider.spotify_provider import SpotifyProvider
    from provider.zerodha_provider import ZerodhaProvider
    from provider.groww_provider import GrowwProvider

    # Only get providers that are in .env
    enabled_providers = os.environ.get('ENABLED_PROVIDERS', '').split(',')
    enabled_providers = [provider.strip().lower() for provider in enabled_providers]

    all_providers = [
        WhatsAppProvider,
        InstagramProvider,
        DiaryProvider,
        ImmichProvider,
        GooglePhotosProvider,
        IMessageProvider,
        HingeProvider,
        GoogleMapsProvider,
        UberProvider,
        GitHubProvider,
        AirtelProvider,
        SpotifyProvider,
        ZerodhaProvider,
        GrowwProvider,
    ]

    if not enabled_providers:
        return all_providers

    return [provider for provider in all_providers if provider.NAME.lower() in enabled_providers]


# These are the words that are removed from the most common words list
# Should be in lowercase
COMMON_WORDS_FOR_USER_STATS = {
    'i',
    'a',
    'h',
    'r',
    'v',
    'k',
    'u',
    'added',
    'media',
    'file',
    'to',
    'is',
    'and',
    'in',
    'this',
    'for',
    'can',
    'was',
    'but',
    'not',
    'am',
    'it',
    'we',
    'my',
    'us',
    'the',
    'so',
    'you',
    'with',
    'are',
    'he',
    'have',
    'will',
    'do',
    'of',
    'if',
    'that',
    'on',
    'or',
    'from',
    'they',
    'at',
    'as',
    'liked',
    'message',
    'reacted',
    'your',
    'be',
    'bhi',
    'hai',
    'what',
    'yes',
    'nhi',
    'rha',
    'no',
    'ok',
    'get',
    'viral',
    'explore',
    'explorepage',
    'reels',
    'trendingreels',
    'its',
    'who',
    'relatable',
    'funny',
    'trending',
    'all',
    'out',
    'edited',
    'some',
    'follow',
    'memes',
    'viralreels',
    'reelsinstagram',
    'fyp',
    'instagood',
    'foryou',
    'has',
    'about',
    'meme',
    'memesdaily',
    'foryoupage',
    'reelitfeelit',
    'tag',

    # Bit more of may be personal words
    'me',
    'kya',
    'ho',
    'hu',
    'kya',
    'see',
    'kr',
    'ka',
    'ki',
    'good',
    'want',
    'tha',
    'by',
    'one',
    'more',
    'aur',
}
