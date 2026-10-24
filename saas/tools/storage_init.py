"""Create the private bucket if it does not exist, then prove it is private (anonymous read + list refused). Never makes a bucket
public; never deletes anything.

    python -m saas.tools.storage_init
"""

from __future__ import annotations

import json
import sys

from saas.config import load_settings
from saas.storage import S3CompatibleStorageBackend, build_storage


def main() -> int:
    settings = load_settings()
    st = build_storage(settings)
    if not isinstance(st, S3CompatibleStorageBackend):
        print(json.dumps({"ok": True, "backend": "local"}))
        return 0
    existing = {b["Name"] for b in st.client.list_buckets().get("Buckets", [])}
    created = False
    if st.bucket not in existing:
        st.client.create_bucket(Bucket=st.bucket)
        created = True
    versioning = "unknown"
    try:
        st.client.put_bucket_versioning(Bucket=st.bucket, VersioningConfiguration={"Status": "Enabled"})
        versioning = st.client.get_bucket_versioning(Bucket=st.bucket).get("Status", "unknown")
    except Exception as exc:  # noqa: BLE001 - not every S3-compatible server supports versioning
        versioning = f"unsupported ({type(exc).__name__})"
    st.assert_private()
    print(json.dumps({"ok": True, "bucket": st.bucket, "created": created, "private": True, "versioning": versioning}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
