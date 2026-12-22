import sys
sys.path.insert(0, '/home/tlife/projects/videoServer/v2')
from models import set_setting, SessionLocal
db = SessionLocal()
set_setting(db, "stream_backend", "webrtc")
db.close()
print("LIVE DB stream_backend -> webrtc")
