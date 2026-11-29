import pandas as pd
import numpy as np
import os
import requests
from io import BytesIO
import zipfile
from datetime import datetime, timedelta
import pytz
import traceback
import sys

# ---------------------------------------------------------
# SETUP & TIME (TEST MODE FOR FRIDAY, NOV 27)
# ---------------------------------------------------------
ist = pytz.timezone('Asia/Kolkata')
today_ist = datetime.now(ist)

# --- TEST MODE DATES ---
execution_date = '2026-11-27'
date_obj = datetime.strptime(execution_date, '%Y-%m-%d')

# --- PRODUCTION MODE DATES (Uncomment for Monday) ---
# if today_ist.weekday() >= 5:
#     print("🛑 Weekend safety switch active. Shutting down.")
#     sys.exit(0)
# execution_date = today_ist.strftime('%Y-%m-%d')
# date_obj = today_ist

# Current Day Formats for URLs
date_str_udiff = date_obj.strftime('%Y%m%d')
date_str_deliv = date_obj.strftime('%d%m%Y')

# Calculate exactly 5 Trading Days Ago (skipping weekends)
def get_5_trading_days_ago(current_date):
    days_to_subtract = 5
    historical = current_date
    while days_to_subtract > 0:
        historical -= timedelta(days=1)
        if historical.weekday() < 5: 
            days_to_subtract -= 1
    return historical

hist_date_obj = get_5_trading_days_ago(date_obj)
hist_str_udiff = hist_date_obj.strftime('%Y%m%d')
hist_str_deliv = hist_date_obj.strftime('%d%m%Y')

DB_FILE = "master_delivery_qty_database.csv"
SECTOR_FILE = "custom_sector_mapping.csv"
excel_filename = f"FO_Markup_Qty_Report_{date_str_udiff}.xlsx"

def write_error_excel(error_msg):
    print(f"⚠️ Triggering Error Excel Output: {error_msg}")
    df = pd.DataFrame({'PIPELINE_ERROR_LOG': [error_msg]})
    df.to_excel(f"FO_Markup_ERROR_LOG_{date_str_udiff}.xlsx", index=False)
    sys.exit(0) 

def get_nse_headers():
    return {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept': '*/*',
        'Accept-Language': 'en-US,en;q=0.9',
        'Referer': 'https://www.nseindia.com/'
    }

def get_col(df, possible_names):
    cols = {c.upper().strip(): c for c in df.columns}
    for name in possible_names:
        if name.upper() in cols:
            return cols[name.upper()]
    return None

def fetch_nse_data(udiff_date, deliv_date, session):
    fo_url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{udiff_date}_F_0000.csv.zip"
    deliv_url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{deliv_date}.csv"

    fo_res = session.get(fo_url, headers=get_nse_headers(), timeout=15)
    if fo_res.status_code != 200: write_error_excel(f"FO Download Failed for {udiff_date}. Status: {fo_res.status_code}")

    deliv_res = session.get(deliv_url, headers=get_nse_headers(), timeout=15)
    if deliv_res.status_code != 200: write_error_excel(f"Deliv Download Failed for {deliv_date}. Status: {deliv_res.status_code}")

    with zipfile.ZipFile(BytesIO(fo_res.content)) as z:
        fo_df = pd.read_csv(z.open(z.namelist()[0]), low_memory=False)
    deliv_df = pd.read_csv(BytesIO(deliv_res.content))

    fo_df.columns = fo_df.columns.str.strip()
    deliv_df.columns = deliv_df.columns.str.strip()
    return fo_df, deliv_df

def process_day_data(fo_df, deliv_file_df):
    series_col = get_col(deliv_file_df, ['SERIES'])
    deliv_eq = deliv_file_df[deliv_file_df[series_col].str.strip() == 'EQ'].copy()
    
    deliv_col = get_col(deliv_eq, ['DELIV_QTY', 'DELIV_PER'])
    vol_col = get_col(deliv_eq, ['TTL_TRD_QNTY', 'TRD_QTY'])
    sym_col_cash = get_col(deliv_eq, ['SYMBOL'])
    
    deliv_eq.rename(columns={sym_col_cash: 'SYMBOL', deliv_col: 'DELIV_QTY', vol_col: 'Total_Volume_Today'}, inplace=True)
    deliv_eq['DELIV_QTY'] = pd.to_numeric(deliv_eq['DELIV_QTY'], errors='coerce')
    deliv_eq['Total_Volume_Today'] = pd.to_numeric(deliv_eq['Total_Volume_Today'], errors='coerce')
    
    fo_sym_col = get_col(fo_df, ['TckrSymb', 'SYMBOL'])
    fo_inst_col = get_col(fo_df, ['FinInstrmTp', 'INSTRUMENT'])
    
    fo_flags = fo_df[fo_df[fo_inst_col] == 'STF'][fo_sym_col].unique()
    deliv_today = deliv_eq[deliv_eq['SYMBOL'].isin(fo_flags)].copy()

    # F&O Logic (Reverse-Engineering the deleted OI Column)
    stf_data = fo_df[fo_df
