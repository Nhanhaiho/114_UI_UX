"""Downloads the ten comparison designs of the thesis into weights/designs (about 110 MB). The final system does not need them.

  python get_designs.py
"""
import hashlib
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

URL = "https://github.com/nakien0205/114/releases/download/designs-v1/homefire-designs.zip"
SHA256 = "f7b663558e4f13b7a48c1992fc28e90964971f72785e54abfdba192d65ca6ab0"
DEST = Path(__file__).resolve().parent / "weights" / "designs"


def main():
    print(f"Downloading {URL}")
    with tempfile.TemporaryDirectory() as tmp:
        z = Path(tmp) / "designs.zip"
        urllib.request.urlretrieve(URL, z)
        if hashlib.sha256(z.read_bytes()).hexdigest() != SHA256:
            sys.exit("The downloaded file does not match the expected SHA-256. Nothing was installed.")
        DEST.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(z) as f:
            f.extractall(DEST)
    print(f"Installed in {DEST}. Restart the backend to see the designs in the model picker.")


if __name__ == "__main__":
    main()
