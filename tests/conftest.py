import sys
from pathlib import Path

# リポジトリ直下の main.py を import できるようにする
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
