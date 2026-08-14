import requests, time
s = requests.Session()
login = s.post('https://web-production-b26e4.up.railway.app/login', data={'password': 'dreamproject'}, allow_redirects=True, timeout=15)
t0 = time.time()
print("Sleeping via Python test endpoint (if we can)")
