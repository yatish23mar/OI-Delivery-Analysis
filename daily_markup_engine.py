import pandas as pd
import numpy as np
import os
import requests
from io import BytesIO
import zipfile
from datetime import datetime
import pytz
import sys

# ---------------------------------------------------------
# SETUP & TIME (TEST MODE FOR FRIDAY, NOV 27)
# ---------------------------------------------------------
ist = pytz.timezone('Asia/Kolkata')
today_ist = datetime.now(ist)

# Hardcoded for the Friday test
date_str_udiff = '20261127'             # Format for FO UDiFF URL (YYYYMMDD)
date_str_deliv = '27112026'             # Format for sec_bhavdata_full (DDMMYYYY)
execution_date = '2026-11-27'

DB_FILE = "master_delivery_qty_database.csv"
SECTOR_FILE = "custom_sector_mapping.csv"

def get_nse_headers():
    return {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9',
        'Referer': 'https://www.nseindia.com/'
    }

def download_nse_files():
    session = requests.Session()
    session.get('https://www.nseindia.com', headers=get_nse_headers(), timeout=10)
    
    # 1. Fetch FO UDiFF (Open Interest)
    print(f"📡 Fetching Derivatives (FO) UDiFF...")
    fo_url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{date_str_udiff}_F_0000.csv.zip"
    fo_res = session.get(fo_url, headers=get_nse_headers(), timeout=15)
    
    # 2. Fetch Full Bhavcopy & Security Deliverable Data (Delivery Qty & Volume)
    print(f"📡 Fetching Full Bhavcopy Deliverable Data...")
    deliv_url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{date_str_deliv}.csv"
    deliv_res = session.get(deliv_url, headers=get_nse_headers(), timeout=15)
    
    if fo_res.status_code == 200 and deliv_res.status_code == 200:
        with zipfile.ZipFile(BytesIO(fo_res.content)) as z:
            fo_df = pd.read_csv(z.open(z.namelist()[0]), low_memory=False)
            
        # The delivery file is a direct CSV, not a zip
        deliv_df = pd.read_csv(BytesIO(deliv_res.content))
        
        print("✅ Both files downloaded successfully!")
        return fo_df, deliv_df
    else:
        print(f"❌ Failed. FO Status: {fo_res.status_code} | Deliv Status: {deliv_res.status_code}")
        sys.exit(1)

def get_col(df, possible_names):
    cols = {c.upper().strip(): c for c in df.columns}
    for name in possible_names:
        if name.upper() in cols:
            return cols[name.upper()]
    return None

def run_daily_analysis():
    print(f"🚀 Starting Automated Markup Analysis (+50% Threshold) for {execution_date}...")
    
    fo_df, deliv_file_df = download_nse_files()
    fo_df.columns = fo_df.columns.str.strip()
    deliv_file_df.columns = deliv_file_df.columns.str.strip()
    
    # --- 1. Process Volume & Delivery Data from sec_bhavdata_full ---
    # Filter for EQ series
    deliv_eq = deliv_file_df[deliv_file_df['SERIES'].str.strip() == 'EQ'].copy()
    
    deliv_col = get_col(deliv_eq, ['DELIV_QTY'])
    vol_col = get_col(deliv_eq, ['TTL_TRD_QNTY', 'TRD_QTY'])
    sym_col_cash = get_col(deliv_eq, ['SYMBOL'])
    
    deliv_eq.rename(columns={sym_col_cash: 'SYMBOL', deliv_col: 'DELIV_QTY', vol_col: 'Total_Volume_Today'}, inplace=True)
    deliv_eq['DELIV_QTY'] = pd.to_numeric(deliv_eq['DELIV_QTY'], errors='coerce')
    deliv_eq['Total_Volume_Today'] = pd.to_numeric(deliv_eq['Total_Volume_Today'], errors='coerce')
    
    # Identify F&O stocks
    fo_sym_col = get_col(fo_df, ['TckrSymb', 'SYMBOL'])
    fo_inst_col = get_col(fo_df, ['FinInstrmTp', 'INSTRUMENT'])
    fo_flags = fo_df[fo_df[fo_inst_col] == 'STF'][fo_sym_col].unique()
    
    deliv_today = deliv_eq[deliv_eq['SYMBOL'].isin(fo_flags)].copy()

    # --- 2. Update Database & 20-DMA ---
    if os.path.exists(DB_FILE):
        master_db = pd.read_csv(DB_FILE)
    else:
        print(f"❌ CRITICAL ERROR: {DB_FILE} not found.")
        sys.exit(1)

    historical_db = master_db[master_db['DATE'] < execution_date].sort_values(by=['SYMBOL', 'DATE'])
    dma_20 = historical_db.groupby('SYMBOL').tail(20).groupby('SYMBOL')['DELIV_QTY'].mean().reset_index()
    dma_20.rename(columns={'DELIV_QTY': 'Delivery_Qty_20_DMA'}, inplace=True)

    new_delivery_records = deliv_today[['SYMBOL', 'DELIV_QTY']].copy()
    new_delivery_records['DATE'] = execution_date
    
    master_db = master_db[master_db['DATE'] != execution_date] 
    master_db = pd.concat([master_db, new_delivery_records], ignore_index=True)
    master_db.to_csv(DB_FILE, index=False)
    print("💾 Updated Master Database saved locally for GitHub Action commit.")

    # --- 3. Process F&O Data (Open Interest & Price) ---
    stf_data = fo_df[fo_df[fo_inst_col] == 'STF'].copy()
    
    oi_col = get_col(stf_data, ['OpnIntrst', 'OPEN_INT'])
