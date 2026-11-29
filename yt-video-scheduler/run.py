"""Development server:  python run.py   (production: gunicorn -w 1 --threads 4 'wsgi:app', see docs/DEPLOYMENT.md)"""
import logging
from app import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
app = create_app()

if __name__ == "__main__":
    import os
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "5000")), debug=False, threaded=True)
