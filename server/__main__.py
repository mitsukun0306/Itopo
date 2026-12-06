"""手元のPCでサーバーを動かす（動作確認用）:  python -m server

http://127.0.0.1:8000 で起動し、データは server/itopo-server.db に保存されます。
"""
import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run("server.app:create_app", factory=True,
                host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")))
