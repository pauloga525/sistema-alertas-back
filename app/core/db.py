from gridfs import AsyncGridFSBucket
from pymongo import ASCENDING, AsyncMongoClient

from .config import get_settings

_client: AsyncMongoClient | None = None


def client() -> AsyncMongoClient:
    global _client
    if _client is None:
        _client = AsyncMongoClient(get_settings().mongo_uri, tz_aware=True)
    return _client


def db():
    return client()[get_settings().db_name]


def fs() -> AsyncGridFSBucket:
    return AsyncGridFSBucket(db())


async def ensure_indexes(d=None) -> None:
    d = d if d is not None else db()
    await d.students.create_index([("alumnoId", ASCENDING), ("anioLectivo", ASCENDING)], unique=True)
    await d.students.create_index("nombreNormalizado")
    await d.students.create_index([("curso.grado", ASCENDING), ("curso.paralelo", ASCENDING)])
    await d.grade_upload_rows.create_index([("uploadId", ASCENDING), ("idx", ASCENDING)], unique=True)
    await d.grade_upload_rows.create_index([("uploadId", ASCENDING), ("hoja", ASCENDING), ("idx", ASCENDING)])
    await d.allowed_users.create_index("email", unique=True)
    await d.grade_versions.create_index([("studentId", ASCENDING), ("subjectId", ASCENDING), ("anioLectivo", ASCENDING), ("aporte", ASCENDING)])
    await d.grade_versions.create_index([("reemplazadoPorUpload", ASCENDING)])
    await d.subjects.create_index("nombreNormalizado", unique=True)
    await d.grades.create_index(
        [("studentId", ASCENDING), ("subjectId", ASCENDING), ("anioLectivo", ASCENDING), ("aporte", ASCENDING)],
        unique=True,
    )
    await d.alerts.create_index(
        [("studentId", ASCENDING), ("subjectId", ASCENDING), ("anioLectivo", ASCENDING)], unique=True
    )
    await d.alerts.create_index([("anioLectivo", ASCENDING), ("fase", ASCENDING)])
    await d.low_insumos.create_index(
        [
            ("studentId", ASCENDING),
            ("subjectId", ASCENDING),
            ("anioLectivo", ASCENDING),
            ("aporte", ASCENDING),
            ("insumo", ASCENDING),
        ],
        unique=True,
    )
    await d.audit_log.create_index([("en", ASCENDING)])


async def close() -> None:
    global _client
    if _client is not None:
        await _client.close()
        _client = None
