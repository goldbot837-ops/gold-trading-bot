web: gunicorn dashboard.app:app --bind 0.0.0.0:$PORT --workers 1 --threads 8 --timeout 300 --worker-class gthread
worker: python gold_autotrader.py
signal: python telegram_signal_service.py
