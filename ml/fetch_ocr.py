"""Download the OpenThai 2.1 OCR Text model (Apache-2.0) into ml/models/ocr/.

Run once: python fetch_ocr.py. Only the model id and revision are sent.
"""
from huggingface_hub import snapshot_download

from plan_ocr import OCR_DIR

REPO_ID = "iapp/OpenThai2.1-OCR-Text-20261118"
REVISION = "v2.1.4"


def main() -> None:
    OCR_DIR.parent.mkdir(parents=True, exist_ok=True)
    path = snapshot_download(
        repo_id=REPO_ID,
        revision=REVISION,
        local_dir=OCR_DIR,
    )
    print(f"model at {path}")


if __name__ == "__main__":
    main()
