import os

os.makedirs("engine", exist_ok=True)
os.makedirs("strategies", exist_ok=True)
os.makedirs("backtest", exist_ok=True)
os.makedirs("data", exist_ok=True)
os.makedirs("logs", exist_ok=True)

for d in ["engine","strategies","backtest"]:
    open(f"{d}/__init__.py","a").close()

print("Folders ready. Now paste each file.")
