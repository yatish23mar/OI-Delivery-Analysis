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
import calendar

# ---------------------------------------------------------
# SETUP & TIME (PRODUCTION MODE)
# ---------------------------------------------------------
ist = pytz.timezone('Asia/Kolkata')
today_ist = datetime.now(ist)

if today_ist.weekday() >= 5:
    print("🛑 Weekend safety switch active. The NSE is closed. Shutting down.")
    sys.exit(0)

DB_FILE = "master_delivery_qty_database.csv"
SECTOR_FILE = "custom_sector_mapping.csv"

def write_error_excel(error_msg, date_str):
    print(f"⚠️ Triggering Error Excel Output: {error_msg}")
    df = pd.DataFrame({'PIPELINE_ERROR_LOG': [error_msg]})
    df.to_excel(f"FO_Markup_ERROR_LOG_{date_str}.xlsx", index=False)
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

# ---------------------------------------------------------
# DATABASE GAP FILLER & SANITIZER
# ---------------------------------------------------------
def sanitize_and_backfill_database(session, target_end_date_obj):
    """
    1. Permanently sanitizes the database by fixing rogue dates.
    2. Scans the last 30 days and patches any missing trading days.
    """
    try:
        if not os.path.exists(DB_FILE):
            print("⚠️ No existing database found. Skipping backfill.")
            return

        master_db = pd.read_csv(DB_FILE)
        
        # --- 1. THE PERMANENT SANITIZER ---
        # Automatically scrub the corrupted dates from the old heal_date bug
        corrections = {
            '2026-09-11': '2026-11-09',
            '2026-10-11': '2026-11-10',
            '2026-09-12': '2026-12-09',
        }
        master_db['DATE'] = master_db['DATE'].replace(corrections)
        master_db['DATE'] = pd.to_datetime(master_db['DATE'], errors='coerce')
        master_db = master_db.dropna(subset=['DATE']) # drop failed parses
        
        # Ensure duplicates from the mix-up are dropped before checking gaps
        master_db = master_db.sort_values(by=['SYMBOL', 'DATE'])
        master_db = master_db.drop_duplicates(subset=['SYMBOL', 'DATE'], keep='last')
        # ----------------------------------

        existing_dates = set(master_db['DATE'].dt.strftime('%Y-%m-%d'))
        target_end_date = target_end_date_obj.replace(hour=0, minute=0, second=0, microsecond=0)
        
        lookback_start = target_end_date - timedelta(days=30)
        current_check = lookback_start
        
        new_data_frames = []
        missing_detected = False
        
        while current_check < target_end_date:
            date_str = current_check.strftime('%Y-%m-%d')
            
            if current_check.weekday() < 5 and date_str not in existing_dates:
                missing_detected = True
                d_date = current_check.strftime('%d%m%Y')
                d_url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d_date}.csv"
                
                ping = session.head(d_url, headers=get_nse_headers(), timeout=10)
                if ping.status_code == 200:
                    print(f"  + Fetching missing delivery file for {date_str}...")
                    res = session.get(d_url, headers=get_nse_headers(), timeout=15)
                    deliv_df = pd.read_csv(BytesIO(res.content))
                    deliv_df.columns = deliv_df.columns.str.strip()
                    
                    series_col = get_col(deliv_df, ['SERIES'])
                    if series_col:
                        deliv_eq = deliv_df[deliv_df[series_col].str.strip() == 'EQ'].copy()
                        sym_col = get_col(deliv_eq, ['SYMBOL'])
                        qty_col = get_col(deliv_eq, ['DELIV_QTY', 'DELIV_PER'])
                        
                        extracted_df = deliv_eq[[sym_col, qty_col]].rename(columns={sym_col: 'SYMBOL', qty_col: 'DELIV_QTY'})
                        extracted_df['DELIV_QTY'] = pd.to_numeric(extracted_df['DELIV_QTY'], errors='coerce')
                        extracted_df['DATE'] = date_str
                        
                        new_data_frames.append(extracted_df)
                    
            current_check += timedelta(days=1)
            
        # Re-save the database (either with gap fills, or just to save the sanitized dates)
        master_db['DATE'] = master_db['DATE'].dt.strftime('%Y-%m-%d')
        if new_data_frames:
            master_db = pd.concat([master_db] + new_data_frames, ignore_index=True)
            
        master_db = master_db.sort_values(by=['SYMBOL', 'DATE'])
        master_db = master_db.drop_duplicates(subset=['SYMBOL', 'DATE'], keep='last')
        master_db.to_csv(DB_FILE, index=False)
        print("✅ Database Sanitization & Continuity Check Complete.")
            
    except Exception as e:
        print(f"⚠️ Gap Fill/Sanitize Warning: {e}. Proceeding with existing DB.")


# ---------------------------------------------------------
# HOLIDAY-RESILIENT FETCHERS
# ---------------------------------------------------------
def fetch_valid_trading_day(target_date_obj, session, fetch_label="Data"):
    for _ in range(7):
        while target_date_obj.weekday() >= 5:
            target_date_obj -= timedelta(days=1)
            
        u_date = target_date_obj.strftime('%Y%m%d')
        d_date = target_date_obj.strftime('%d%m%Y')
        
        f_url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{u_date}_F_0000.csv.zip"
        d_url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d_date}.csv"
        
        ping = session.head(f_url, headers=get_nse_headers(), timeout=10)
        
        if ping.status_code == 200:
            print(f"📡 Found valid {fetch_label} trading day on NSE Server: {target_date_obj.strftime('%Y-%m-%d')}")
            
            fo_full = session.get(f_url, headers=get_nse_headers(), timeout=15)
            deliv_full = session.get(d_url, headers=get_nse_headers(), timeout=15)
            
            with zipfile.ZipFile(BytesIO(fo_full.content)) as z:
                fo_df = pd.read_csv(z.open(z.namelist()[0]), low_memory=False)
            deliv_df = pd.read_csv(BytesIO(deliv_full.content))
            
            fo_df.columns = fo_df.columns.str.strip()
            deliv_df.columns = deliv_df.columns.str.strip()
            return target_date_obj, fo_df, deliv_df
            
        print(f"⚠️ NSE Holiday or Missing File detected on {target_date_obj.strftime('%Y-%m-%d')}. Stepping backward 1 day...")
        target_date_obj -= timedelta(days=1)
        
    write_error_excel(f"Failed to find valid {fetch_label} files within 7-day window.", today_ist.strftime('%Y%m%d'))

def get_5_trading_days_ago(current_date_obj, session):
    days_to_subtract = 5
    historical_obj = current_date_obj
    
    while days_to_subtract > 0:
        historical_obj -= timedelta(days=1)
        if historical_obj.weekday() >= 5:
            continue
            
        u_date = historical_obj.strftime('%Y%m%d')
        f_url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{u_date}_F_0000.csv.zip"
        
        ping = session.head(f_url, headers=get_nse_headers(), timeout=10)
        if ping.status_code == 200:
            days_to_subtract -= 1
            
    return historical_obj

def get_latest_expiry_target(current_date):
    c = calendar.Calendar(firstweekday=calendar.MONDAY)
    monthcal = c.monthdatescalendar(current_date.year, current_date.month)
    tuesdays = [d for w in monthcal for d in w if d.weekday() == calendar.TUESDAY and d.month == current_date.month]
    last_tuesday = tuesdays[-1]
    
    if current_date.date() <= last_tuesday:
        first_day = current_date.replace(day=1)
        prev_month_day = first_day - timedelta(days=1)
        monthcal = c.monthdatescalendar(prev_month_day.year, prev_month_day.month)
        tuesdays = [d for w in monthcal for d in w if d.weekday() == calendar.TUESDAY and d.month == prev_month_day.month]
        last_tuesday = tuesdays[-1]
        
    return datetime.combine(last_tuesday, datetime.min.time()).replace(tzinfo=ist)

# ---------------------------------------------------------
# DATA PROCESSING ENGINE
# ---------------------------------------------------------
def process_day_data(fo_df, deliv_file_df, file_date_obj, drop_expiry_date=None):
    series_col = get_col(deliv_file_df, ['SERIES'])
    deliv_eq = deliv_file_df[deliv_file_df[series_col].str.strip() == 'EQ'].copy()
    
    deliv_col = get_col(deliv_eq, ['DELIV_QTY', 'DELIV_PER'])
    vol_col = get_col(deliv_eq, ['TTL_TRD_QNTY', 'TRD_QTY'])
    sym_col_cash = get_col(deliv_eq, ['SYMBOL'])
    prev_close_cash_col = get_col(deliv_eq, ['PREV_CLOSE'])
    close_cash_col = get_col(deliv_eq, ['CLOSE_PRICE', 'CLOSE'])
    
    deliv_eq.rename(columns={
        sym_col_cash: 'SYMBOL', 
        deliv_col: 'DELIV_QTY', 
        vol_col: 'Total_Volume_Today',
        prev_close_cash_col: 'PREV_CLOSE_CASH',
        close_cash_col: 'CLOSE_CASH'
    }, inplace=True)
    
    deliv_eq['DELIV_QTY'] = pd.to_numeric(deliv_eq['DELIV_QTY'], errors='coerce')
    deliv_eq['Total_Volume_Today'] = pd.to_numeric(deliv_eq['Total_Volume_Today'], errors='coerce')
    
    fo_sym_col = get_col(fo_df, ['TckrSymb', 'SYMBOL'])
    fo_inst_col = get_col(fo_df, ['FinInstrmTp', 'INSTRUMENT'])
    
    fo_flags = fo_df[fo_df[fo_inst_col] == 'STF'][fo_sym_col].unique()
    deliv_today_fo = deliv_eq[deliv_eq['SYMBOL'].isin(fo_flags)].copy()

    stf_data = fo_df[fo_df[fo_inst_col] == 'STF'].copy()
    
    oi_col = get_col(stf_data, ['OpnIntrst', 'OPEN_INT'])
    chng_oi_col = get_col(stf_data, ['ChngInOpnIntrst'])
    und_col = get_col(stf_data, ['UndrlygPric', 'UNDERLYING_VALUE'])
    expiry_col = get_col(stf_data, ['XpryDt', 'EXPIRY_DT'])
    
    stf_data['XpryDt_Parsed'] = pd.to_datetime(stf_data[expiry_col], format='mixed')
    stf_data[oi_col] = pd.to_numeric(stf_data[oi_col], errors='coerce').fillna(0)
    stf_data[chng_oi_col] = pd.to_numeric(stf_data[chng_oi_col], errors='coerce').fillna(0)
    
    stf_data['Agg_OI_Today'] = stf_data[oi_col]
    stf_data['Agg_OI_Yesterday'] = stf_data[oi_col] - stf_data[chng_oi_col]
    
    # Target "Underlying Price" for spot vs spot momentum 
    near_month_idx = stf_data.groupby(fo_sym_col)['XpryDt_Parsed'].idxmin()
    near_month_df = stf_data.loc[near_month_idx].copy()
    near_month_df.rename(columns={fo_sym_col: 'SYMBOL', und_col: 'CLOSE'}, inplace=True)
    near_month_df['CLOSE'] = pd.to_numeric(near_month_df['CLOSE'], errors='coerce')
    
    # Fallback safety: If F&O underlying is 0 or NaN, use Cash Market close
    cash_close_map = deliv_eq.set_index('SYMBOL')['CLOSE_CASH']
    near_month_df['CLOSE'] = near_month_df.apply(
        lambda row: cash_close_map.get(row['SYMBOL']) if pd.isna(row['CLOSE']) or row['CLOSE'] == 0 else row['CLOSE'], 
        axis=1
    )
    
    file_min_expiry = stf_data['XpryDt_Parsed'].min().date()
    is_file_expiry_day = (file_min_expiry == file_date_obj.date())
    
    date_to_drop = None
    if is_file_expiry_day:
        date_to_drop = file_min_expiry
    elif drop_expiry_date is not None:
        date_to_drop = drop_expiry_date
        
    if date_to_drop is not None:
        oi_calc_df = stf_data[stf_data['XpryDt_Parsed'].dt.date > date_to_drop]
    else:
        oi_calc_df = stf_data
    
    oi_agg = oi_calc_df.groupby(fo_sym_col)[['Agg_OI_Yesterday', 'Agg_OI_Today']].sum().reset_index()
    oi_agg.rename(columns={fo_sym_col: 'SYMBOL'}, inplace=True)

    day_merged = pd.merge(near_month_df[['SYMBOL', 'CLOSE']], deliv_eq[['SYMBOL', 'PREV_CLOSE_CASH']], on='SYMBOL', how='left')
    day_merged.rename(columns={'PREV_CLOSE_CASH': 'PREV_CLOSE'}, inplace=True)
    
    day_merged = pd.merge(day_merged, oi_agg, on='SYMBOL')
    day_merged = pd.merge(day_merged, deliv_today_fo[['SYMBOL', 'Total_Volume_Today', 'DELIV_QTY']], on='SYMBOL', how='inner')
    
    return day_merged, deliv_eq, date_to_drop

# ---------------------------------------------------------
# MAIN PIPELINE EXECUTION
# ---------------------------------------------------------
def run_daily_analysis():
    try:
        print(f"🚀 Starting Holiday-Resilient Automation...")
        
        session = requests.Session()
        session.get('https://www.nseindia.com', headers=get_nse_headers(), timeout=10)

        # 0. Sanitize and backfill missing days in DB before running today's fetch
        print("\n📡 Validating Database Continuity...")
        sanitize_and_backfill_database(session, today_ist)

        # --- 1. Fetch Today's Data ---
        print("\n📡 Fetching 'Today' Data...")
        actual_today_obj, fo_df_today, deliv_df_today = fetch_valid_trading_day(today_ist, session, "Today")
        
        execution_date = actual_today_obj.strftime('%Y-%m-%d')
        excel_filename = f"FO_Markup_Qty_Report_{actual_today_obj.strftime('%Y%m%d')}.xlsx"
        
        df_today, full_cash_today, dropped_expiry_date = process_day_data(fo_df_today, deliv_df_today, actual_today_obj)
        df_today = df_today[df_today['SYMBOL'] != 'VEDL']

        # --- 2. Fetch 5 Days Ago Data ---
        print("\n📡 Calculating exact 5 Trading Days Ago...")
        target_5d_obj = get_5_trading_days_ago(actual_today_obj, session)
        
        print(f"📡 Fetching '5 Days Ago' Data (Target: {target_5d_obj.strftime('%Y-%m-%d')})...")
        actual_5d_obj, fo_df_hist, deliv_df_hist = fetch_valid_trading_day(target_5d_obj, session, "5D Hist")
        
        df_hist, _, _ = process_day_data(fo_df_hist, deliv_df_hist, actual_5d_obj, drop_expiry_date=dropped_expiry_date)
        df_hist = df_hist[df_hist['SYMBOL'] != 'VEDL']

        # --- 3. Fetch Expiry Date Data ---
        target_expiry = get_latest_expiry_target(actual_today_obj)
        print("\n📡 Fetching Expiry Data...")
        exp_date_obj, fo_df_exp, deliv_df_exp = fetch_valid_trading_day(target_expiry, session, "Expiry")
        exp_date_str = exp_date_obj.strftime('%Y-%m-%d')
        
        fo_inst_col = get_col(fo_df_exp, ['FinInstrmTp', 'INSTRUMENT'])
        fo_sym_col = get_col(fo_df_exp, ['TckrSymb', 'SYMBOL'])
        stf_exp = fo_df_exp[fo_df_exp[fo_inst_col] == 'STF'].copy()
        
        und_col_exp = get_col(stf_exp, ['UndrlygPric', 'UNDERLYING_VALUE'])
        price_exp_df = stf_exp.drop_duplicates(subset=[fo_sym_col])[[fo_sym_col, und_col_exp]].copy()
        price_exp_df.rename(columns={fo_sym_col: 'SYMBOL', und_col_exp: 'Close_On_Expiry'}, inplace=True)
        
        series_col_exp = get_col(deliv_df_exp, ['SERIES'])
        deliv_eq_exp = deliv_df_exp[deliv_df_exp[series_col_exp].str.strip() == 'EQ']
        sym_col_cash_exp = get_col(deliv_eq_exp, ['SYMBOL'])
        close_cash_col_exp = get_col(deliv_eq_exp, ['CLOSE_PRICE', 'CLOSE'])
        
        cash_exp_map = deliv_eq_exp.set_index(sym_col_cash_exp)[close_cash_col_exp]
        price_exp_df['Close_On_Expiry'] = pd.to_numeric(price_exp_df['Close_On_Expiry'], errors='coerce')
        price_exp_df['Close_On_Expiry'] = price_exp_df.apply(
            lambda row: cash_exp_map.get(row['SYMBOL']) if pd.isna(row['Close_On_Expiry']) or row['Close_On_Expiry'] == 0 else row['Close_On_Expiry'], 
            axis=1
        )
        
        expiry_col = get_col(stf_exp, ['XpryDt', 'EXPIRY_DT'])
        oi_col = get_col(stf_exp, ['OpnIntrst', 'OPEN_INT'])
        
        stf_exp['XpryDt_Parsed'] = pd.to_datetime(stf_exp[expiry_col], format='mixed')
        stf_exp[oi_col] = pd.to_numeric(stf_exp[oi_col], errors='coerce').fillna(0)
        
        near_month_series = stf_exp.groupby(fo_sym_col)['XpryDt_Parsed'].transform('min')
        stf_next_months = stf_exp[stf_exp['XpryDt_Parsed'] > near_month_series]
        oi_exp_df = stf_next_months.groupby(fo_sym_col)[oi_col].sum().reset_index()
        oi_exp_df.rename(columns={fo_sym_col: 'SYMBOL', oi_col: 'Base_OI_On_Expiry'}, inplace=True)

        # --- 4. Database Updates & Deduplication ---
        if os.path.exists(DB_FILE):
            master_db = pd.read_csv(DB_FILE)
            master_db['DATE'] = pd.to_datetime(master_db['DATE'], errors='coerce').dt.strftime('%Y-%m-%d')
        else:
            master_db = pd.DataFrame(columns=['SYMBOL', 'DELIV_QTY', 'DATE'])
            
        new_records = full_cash_today[['SYMBOL', 'DELIV_QTY']].copy()
        new_records['DATE'] = execution_date 
        
        master_db = pd.concat([master_db, new_records], ignore_index=True)
        master_db = master_db.sort_values(by=['SYMBOL', 'DATE'])
        master_db = master_db.drop_duplicates(subset=['SYMBOL', 'DATE'], keep='last')
        master_db.to_csv(DB_FILE, index=False)
        
        historical_db = master_db[master_db['DATE'] < execution_date].sort_values(by=['SYMBOL', 'DATE'])
        dma_20_1d = historical_db.groupby('SYMBOL').tail(20).groupby('SYMBOL')['DELIV_QTY'].mean().reset_index()
        dma_20_1d.rename(columns={'DELIV_QTY': 'Delivery_Qty_20_DMA_1D'}, inplace=True)

        deliv_5d_avg = historical_db.groupby('SYMBOL').tail(4) 
        deliv_5d_avg = pd.concat([deliv_5d_avg, df_today[['SYMBOL', 'DELIV_QTY']].assign(DATE=execution_date)])
        avg_5d = deliv_5d_avg.groupby('SYMBOL')['DELIV_QTY'].mean().reset_index()
        avg_5d.rename(columns={'DELIV_QTY': 'Avg_Deliv_5D'}, inplace=True)

        historical_prev_20 = historical_db.groupby('SYMBOL').apply(lambda x: x.iloc[:-4].tail(20)).reset_index(drop=True)
        avg_20d_prev = historical_prev_20.groupby('SYMBOL')['DELIV_QTY'].mean().reset_index()
        avg_20d_prev.rename(columns={'DELIV_QTY': 'Avg_Deliv_20D_prev'}, inplace=True)
        
        db_since_exp = master_db[(master_db['DATE'] > exp_date_str) & (master_db['DATE'] <= execution_date)]
        avg_deliv_since_exp = db_since_exp.groupby('SYMBOL')['DELIV_QTY'].mean().reset_index()
        avg_deliv_since_exp.rename(columns={'DELIV_QTY': 'Avg_Deliv_Since_Expiry'}, inplace=True)
        
        db_upto_exp = master_db[master_db['DATE'] <= exp_date_str].sort_values(by=['SYMBOL', 'DATE'])
        avg_deliv_30d_exp = db_upto_exp.groupby('SYMBOL').tail(30).groupby('SYMBOL')['DELIV_QTY'].mean().reset_index()
        avg_deliv_30d_exp.rename(columns={'DELIV_QTY': 'Avg_Deliv_30D_UpTo_Expiry'}, inplace=True)

        # --- 5. Merge Everything ---
        df_hist_trimmed = df_hist[['SYMBOL', 'CLOSE', 'Agg_OI_Today']].rename(
            columns={'CLOSE': 'Close_5D_ago', 'Agg_OI_Today': 'OI_5D_ago'}
        )
        
        final_df = pd.merge(df_today, df_hist_trimmed, on='SYMBOL', how='inner')
        final_df = pd.merge(final_df, price_exp_df, on='SYMBOL', how='left')
        final_df = pd.merge(final_df, oi_exp_df, on='SYMBOL', how='left')
        
        final_df = pd.merge(final_df, dma_20_1d, on='SYMBOL', how='left')
        final_df = pd.merge(final_df, avg_5d, on='SYMBOL', how='left')
        final_df = pd.merge(final_df, avg_20d_prev, on='SYMBOL', how='left')
        final_df = pd.merge(final_df, avg_deliv_since_exp, on='SYMBOL', how='left')
        final_df = pd.merge(final_df, avg_deliv_30d_exp, on='SYMBOL', how='left')

        # --- 6. Calculate Action Metrics ---
        final_df['Price_Change_Pct_1D'] = ((final_df['CLOSE'] - final_df['PREV_CLOSE']) / final_df['PREV_CLOSE']) * 100
        final_df['Price_Action_1D'] = np.where(final_df['CLOSE'] > final_df['PREV_CLOSE'], 'UP', 'DOWN')
        final_df['OI_Change_Pct_1D'] = ((final_df['Agg_OI_Today'] - final_df['Agg_OI_Yesterday']) / final_df['Agg_OI_Yesterday'].replace(0, np.nan)) * 100
        final_df['OI_Action_1D'] = np.where(final_df['OI_Change_Pct_1D'] > 0, 'UP', 'DOWN')

        final_df['Price_Change_Pct_5D'] = ((final_df['CLOSE'] - final_df['Close_5D_ago']) / final_df['Close_5D_ago']) * 100
        final_df['Price_Action_5D'] = np.where(final_df['Price_Change_Pct_5D'] > 0, 'UP', 'DOWN')
        final_df['OI_Change_Pct_5D'] = ((final_df['Agg_OI_Today'] - final_df['OI_5D_ago']) / final_df['OI_5D_ago']) * 100
        final_df['OI_Action_5D'] = np.where(final_df['OI_Change_Pct_5D'] > 0, 'UP', 'DOWN')
        
        final_df['Price_Change_Pct_Exp'] = ((final_df['CLOSE'] - final_df['Close_On_Expiry']) / final_df['Close_On_Expiry']) * 100
        final_df['Price_Action_Exp'] = np.where(final_df['Price_Change_Pct_Exp'] > 0, 'UP', 'DOWN')
        final_df['OI_Change_Pct_Exp'] = ((final_df['Agg_OI_Today'] - final_df['Base_OI_On_Expiry']) / final_df['Base_OI_On_Expiry'].replace(0, np.nan)) * 100
        final_df['OI_Action_Exp'] = np.where(final_df['OI_Change_Pct_Exp'] > 0, 'UP', 'DOWN')

        # --- 7. Markup Logics ---
        def get_markup(p_pct, o_pct, p_act, o_act, deliv_val, conviction_threshold):
            if pd.isna(p_pct) or pd.isna(o_pct): return 'Data Missing'
            if abs(p_pct) < 1.0 and abs(o_pct) < 1.0: return 'flat/no action'
            if p_act == 'UP' and o_act == 'UP':
                return 'High-Conviction Long Buildup' if deliv_val > conviction_threshold else 'Speculative Long Buildup'
            elif p_act == 'DOWN' and o_act == 'UP':
                return 'High-Conviction Short Buildup' if deliv_val > conviction_threshold else 'Speculative Short Buildup'
            elif p_act == 'UP' and o_act == 'DOWN':
                return 'High-Conviction Short Covering' if deliv_val > conviction_threshold else 'Routine Short Covering'
            elif p_act == 'DOWN' and o_act == 'DOWN':
                return 'High-Conviction Long Unwinding' if deliv_val > conviction_threshold else 'Routine Long Unwinding'
            return 'Consolidation'

        final_df['Markup_1D'] = final_df.apply(lambda row: get_markup(
            row['Price_Change_Pct_1D'], row['OI_Change_Pct_1D'], row['Price_Action_1D'], row['OI_Action_1D'], 
            row['DELIV_QTY'], row['Delivery_Qty_20_DMA_1D'] * 1.50
        ), axis=1)

        final_df['Markup_5D'] = final_df.apply(lambda row: get_markup(
            row['Price_Change_Pct_5D'], row['OI_Change_Pct_5D'], row['Price_Action_5D'], row['OI_Action_5D'], 
            row['Avg_Deliv_5D'], row['Avg_Deliv_20D_prev'] * 1.50
        ), axis=1)
        
        final_df['Markup_Exp'] = final_df.apply(lambda row: get_markup(
            row['Price_Change_Pct_Exp'], row['OI_Change_Pct_Exp'], row['Price_Action_Exp'], row['OI_Action_Exp'], 
            row['Avg_Deliv_Since_Expiry'], row['Avg_Deliv_30D_UpTo_Expiry'] * 1.50
        ), axis=1)

        # --- 8. Custom Sectors & Formatting ---
        try:
            sectors_df = pd.read_csv(SECTOR_FILE)
            sector_map = dict(zip(sectors_df['SYMBOL'].str.strip(), sectors_df['SECTOR'].str.strip()))
        except Exception:
            sector_map = {}
            
        final_df['SECTOR'] = final_df['SYMBOL'].map(sector_map).fillna('MISCELLANEOUS')
        
        cols_to_round = ['Price_Change_Pct_1D', 'OI_Change_Pct_1D', 'Delivery_Qty_20_DMA_1D', 
                         'Price_Change_Pct_5D', 'OI_Change_Pct_5D', 'Avg_Deliv_5D', 'Avg_Deliv_20D_prev',
                         'Price_Change_Pct_Exp', 'OI_Change_Pct_Exp', 'Avg_Deliv_Since_Expiry', 'Avg_Deliv_30D_UpTo_Expiry']
        for c in cols_to_round:
            if c in final_df.columns:
                final_df[c] = final_df[c].round(2)

        # --- 9. Build DataFrames for the 6 Sheets ---
        out_1D_cols = ['SYMBOL', 'SECTOR', 'PREV_CLOSE', 'CLOSE', 'Price_Change_Pct_1D', 'Agg_OI_Yesterday', 'Agg_OI_Today', 'OI_Change_Pct_1D', 'Total_Volume_Today', 'DELIV_QTY', 'Delivery_Qty_20_DMA_1D', 'Markup_1D']
        out_5D_cols = ['SYMBOL', 'SECTOR', 'Close_5D_ago', 'CLOSE', 'Price_Change_Pct_5D', 'OI_5D_ago', 'Agg_OI_Today', 'OI_Change_Pct_5D', 'Avg_Deliv_5D', 'Avg_Deliv_20D_prev', 'Markup_5D']
        out_Exp_cols = ['SYMBOL', 'SECTOR', 'Close_On_Expiry', 'CLOSE', 'Price_Change_Pct_Exp', 'Base_OI_On_Expiry', 'Agg_OI_Today', 'OI_Change_Pct_Exp', 'Avg_Deliv_Since_Expiry', 'Avg_Deliv_30D_UpTo_Expiry', 'Markup_Exp']
        
        df_1D = final_df[out_1D_cols].rename(columns={'PREV_CLOSE': 'Close_Yesterday', 'CLOSE': 'Close_Today', 'DELIV_QTY': 'Deliv_Qty_Today'}).sort_values(by=['Markup_1D', 'SYMBOL'])
        df_5D = final_df[out_5D_cols].rename(columns={'CLOSE': 'Close_Today'}).sort_values(by=['Markup_5D', 'SYMBOL'])
        df_Exp = final_df[out_Exp_cols].rename(columns={'CLOSE': 'Close_Today'}).sort_values(by=['Markup_Exp', 'SYMBOL'])
        
        hc_categories = ['High-Conviction Long Buildup', 'High-Conviction Short Buildup', 'High-Conviction Short Covering', 'High-Conviction Long Unwinding']
        
        def build_summary(df, markup_col, pct_col):
            df['Abs_Change'] = df[pct_col].abs()
            sum_df = pd.concat([df[df[markup_col] == cat].sort_values(by='Abs_Change', ascending=False).head(5) for cat in hc_categories if not df[df[markup_col] == cat].empty]) if not df.empty else pd.DataFrame()
            if not sum_df.empty: sum_df.drop(columns=['Abs_Change'], inplace=True)
            df.drop(columns=['Abs_Change'], inplace=True, errors='ignore')
            return sum_df

        sum_1D = build_summary(df_1D, 'Markup_1D', 'Price_Change_Pct_1D')
        sum_5D = build_summary(df_5D, 'Markup_5D', 'Price_Change_Pct_5D')
        sum_Exp = build_summary(df_Exp, 'Markup_Exp', 'Price_Change_Pct_Exp')

        # --- 10. Export to Excel ---
        with pd.ExcelWriter(excel_filename, engine='openpyxl') as writer:
            df_1D.to_excel(writer, sheet_name='1D Full Analysis', index=False)
            sum_1D.to_excel(writer, sheet_name='1D HC Summary', index=False)
            df_5D.to_excel(writer, sheet_name='5D Full Analysis', index=False)
            sum_5D.to_excel(writer, sheet_name='5D HC Summary', index=False)
            df_Exp.to_excel(writer, sheet_name='Expiry Full Analysis', index=False)
            sum_Exp.to_excel(writer, sheet_name='Expiry HC Summary', index=False)
                
        print(f"🎯 Advanced 6-Sheet Analysis complete! Saved as: {excel_filename}")

    except Exception as e:
        error_trace = traceback.format_exc()
        write_error_excel(f"FATAL PYTHON CRASH:\n{error_trace}", today_ist.strftime('%Y%m%d'))

if __name__ == "__main__":
    run_daily_analysis()
