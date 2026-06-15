import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

backend_dir = r"C:\Users\HP\Desktop\Nouveau dossier\ccms_work\backend"
for root, dirs, files in os.walk(backend_dir):
    for file in files:
        if file.endswith(".py"):
            path = os.path.join(root, file)
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for i, line in enumerate(f):
                    if "users" in line or "register" in line:
                        print(f"{file}:{i+1}: {line.strip()}")
