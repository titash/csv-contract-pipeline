"""Generate a realistic customers CSV for contracts/customers.json.

    python bench/generate.py 1000000 bench/data/customers_1m.csv

About 97% of rows are valid. The rest carry one of the problems real
feeds have: bad emails, out-of-range ages, impossible dates, 7-digit
fractions, wrong flags, duplicate ids, short and long rows, overlong or
non-ASCII text. Valid rows include quoted delimiters, NULLs and Unicode
names. The output is the same for the same row count and seed.
"""

import random
import sys
from pathlib import Path

FIRST = ["Anna", "Björn", "Chen", "Dana", "Eli", "Fay", "Gus", "Hal",
         "Ines", "Jürgen", "Kofi", "Lena", "Mateo", "Noor", "Olga",
         "Priya", "Quinn", "Rosa", "Sven", "Tomás", "Uma", "Viktor",
         "Wei", "Ximena", "Yusuf", "Zoë"]
DOMAINS = ["example.com", "mail.se", "corp.io", "data.dev"]


def ts(r):
    return (f"20{r.randint(20, 26)}-{r.randint(1, 12):02d}-{r.randint(1, 28):02d} "
            f"{r.randint(0, 23):02d}:{r.randint(0, 59):02d}:{r.randint(0, 59):02d}."
            f"{r.randint(0, 999999):06d}")


def good_row(r, cid):
    first = r.choice(FIRST)
    if r.random() < 0.02:
        first = f'"{first}; Jr."'                 # quoted delimiter
    email = f"{first.strip(chr(34)).split(';')[0].lower()}.{cid}@{r.choice(DOMAINS)}"
    if not email.isascii():
        email = f"user.{cid}@{r.choice(DOMAINS)}"
    if r.random() < 0.05:
        email = r.choice(["", "NULL"])            # nullable
    age = "" if r.random() < 0.05 else str(r.randint(18, 95))
    balance = f"{r.randint(0, 99999)}.{r.randint(0, 99):02d}"
    return [str(cid), first, email, age, balance, r.choice("01"), ts(r)]


def break_row(r, row, cid, prev_ids):
    kind = r.randrange(14)
    if kind == 0:
        row[2] = "not-an-email"
    elif kind == 1:
        row[3] = str(-r.randint(1, 9))
    elif kind == 2:
        row[3] = str(r.randint(151, 999))
    elif kind == 3:
        row[4] = r.choice(["abc", "12,50", "1e3", "N/A"])
    elif kind == 4:
        row[4] = f"{r.randint(0, 999)}.{r.randint(100, 999)}"   # 3 decimals
    elif kind == 5:
        row[6] = f"2026-02-{r.randint(29, 31)} 08:00:00.000000"
    elif kind == 6:
        row[6] = row[6] + "7"                     # 7 fractional digits
    elif kind == 7:
        row[5] = r.choice(["yes", "true", "2", "Y"])
    elif kind == 8 and prev_ids:
        row[0] = str(r.choice(prev_ids))          # duplicate id
    elif kind == 9:
        row = row[:-1]                            # missing field
    elif kind == 10:
        row = row + ["extra"]                     # extra field
    elif kind == 11:
        row[2] = f"jörg.{cid}@{r.choice(DOMAINS)}"  # non-ASCII in varchar
    elif kind == 12:
        row[1] = "X" * 60                         # longer than 50
    else:
        row[1] = ""                               # required
    return row


def generate(n, path, seed=42, error_rate=0.03):
    r = random.Random(seed)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cid = 1000
    recent = []
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("customer_id;first_name;email;age;balance;is_active;created_at\n")
        buf = []
        for _ in range(n):
            cid += r.randint(1, 3)
            row = good_row(r, cid)
            if r.random() < error_rate:
                row = break_row(r, row, cid, recent)
            buf.append(";".join(row))
            if len(recent) < 1000:
                recent.append(cid)
            elif r.random() < 0.01:
                recent[r.randrange(1000)] = cid
            if len(buf) >= 10000:
                f.write("\n".join(buf) + "\n")
                buf.clear()
        if buf:
            f.write("\n".join(buf) + "\n")


if __name__ == "__main__":
    generate(int(sys.argv[1]), sys.argv[2])
