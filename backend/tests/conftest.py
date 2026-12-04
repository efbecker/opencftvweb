import os
import sys

from cryptography.fernet import Fernet

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("WEBCFTV_JWT_SECRET", "test-secret-" + "x" * 40)
os.environ.setdefault("WEBCFTV_FERNET_KEY", Fernet.generate_key().decode())
os.environ.setdefault("WEBCFTV_COOKIE_SECURE", "false")
