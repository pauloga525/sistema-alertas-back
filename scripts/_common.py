from pymongo import AsyncMongoClient

from app.core.config import DB_NAMES, get_settings


def database_for(env: str):
    client = AsyncMongoClient(get_settings().mongo_uri, tz_aware=True)
    return client, client[DB_NAMES[env]]
