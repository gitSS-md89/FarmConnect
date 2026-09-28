"""One-off migration: move base64 images already stored in MongoDB to object storage.

Run once after S3_* variables are set (same .env as the server):
    cd backend && python scripts/migrate_images.py            # dry run: counts only
    cd backend && python scripts/migrate_images.py --apply    # upload and rewrite records
Safe to re-run: records that already hold a URL are skipped.
"""
import asyncio
import re
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from farmhand import config as cfg, core  # noqa: E402

TARGETS = [
    # collection, field, owner field, storage prefix, new field (None = same field)
    ('users', 'picture', 'user_id', 'avatars', None),
    ('users', 'background_image', 'user_id', 'backgrounds', None),
    ('farms', 'logo', 'owner_id', 'logos', None),
    ('posts', 'image_base64', 'user_id', 'posts', 'image_url'),
]


async def main(apply: bool):
    if not (cfg.S3_BUCKET and cfg.S3_PUBLIC_BASE_URL):
        sys.exit('Set S3_BUCKET, S3_PUBLIC_BASE_URL, S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY (and S3_ENDPOINT_URL for R2) first.')
    db = core.db
    for coll, field, owner, prefix, new_field in TARGETS:
        q = {field: {"$exists": True, "$nin": [None, ""], "$not": re.compile(r"^https?://")}}
        n = await db[coll].count_documents(q)
        print(f"{coll}.{field}: {n} to migrate")
        if not apply:
            continue
        done = failed = 0
        async for doc in db[coll].find(q, {"_id": 1, field: 1, owner: 1}):
            try:
                url = await core.store_image(doc[field], f"{prefix}/{doc.get(owner, 'unknown')}")
                update = {"$set": {new_field or field: url}}
                if new_field:
                    update["$unset"] = {field: ""}
                await db[coll].update_one({"_id": doc["_id"]}, update)
                done += 1
            except Exception as e:  # invalid legacy data: clear it rather than keep megabytes around
                print(f"  {coll} {doc['_id']}: {e}; clearing field")
                await db[coll].update_one({"_id": doc["_id"]}, {"$unset": {field: ""}})
                failed += 1
        print(f"  migrated {done}, cleared {failed}")


if __name__ == '__main__':
    asyncio.run(main('--apply' in sys.argv))
