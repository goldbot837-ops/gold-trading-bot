web: gunicorn dashboard.app:app --bind 0.0.0.0:${PORT:-5000} --workers 1 --threads 8 --timeout 120 --worker-class gthread
worker: python gold_autotrader.py
signal: python telegram_signal_service.py
