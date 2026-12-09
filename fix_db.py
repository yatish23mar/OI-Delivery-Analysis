import pandas as pd

DB_FILE = "master_delivery_qty_database.csv"
df = pd.read_csv(DB_FILE)

# Dictionary mapping the corrupted dates back to their true dates
corrections = {
    '2026-09-11': '2026-11-09', # Nov 9
    '2026-10-11': '2026-11-10', # Nov 10
    '2026-11-11': '2026-11-11', # Nov 11 (Actually unchanged, but listed for safety)
    '2026-09-12': '2026-12-09', # Dec 9
}

# Apply the corrections
df['DATE'] = df['DATE'].replace(corrections)

# Re-sort to ensure chronological order is perfect
df = df.sort_values(by=['SYMBOL', 'DATE'])

# Save over the old file
df.to_csv(DB_FILE, index=False)
print("✅ Database dates successfully repaired!")
