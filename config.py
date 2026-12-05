import os


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "tiaximaroa-flask-secret-2026")
    MYSQL_CONFIG = {
        "host": os.environ.get("MYSQL_HOST", "127.0.0.1"),
        "port": int(os.environ.get("MYSQL_PORT", 3306)),
        "user": os.environ.get("MYSQL_USER", "root"),
        "password": os.environ.get("MYSQL_PASSWORD", ""),
        "database": os.environ.get("MYSQL_DB", "tiaximaroa"),
        "autocommit": False,
    }