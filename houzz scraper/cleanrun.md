cd "C:\Users\Musa Sarfraz\Desktop\us hous"

# (smart safety step first — clean.py REWRITES master, so back it up)
Copy-Item master_leads.csv "master_leads.backup_2026-10-30.csv"

# 1. clean each file into master (nj.csv NEEDS the --state flag):
.\.venv\Scripts\python.exe clean.py nj.csv --state "New Jersey"
.\.venv\Scripts\python.exe clean.py houzz_leads_michigan.csv

# 2. preview how many NEW leads would go out (read-only, writes nothing):
.\.venv\Scripts\python.exe daily.py --dry-run

# 3. actually build today's send file + log them as sent:
.\.venv\Scripts\python.exe daily.py
