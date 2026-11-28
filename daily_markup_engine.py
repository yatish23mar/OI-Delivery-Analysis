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

# HARDCODED TEST DATES
date_str = '20261127' 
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

def download_udiff_files():
    # if today_ist.weekday() >= 5: 
    #     print("🛑 Weekend safety switch active. Shutting down.")
    #     sys.exit(0)

    session = requests.Session()
    session.get('https://www.nseindia.com', headers=get_nse_headers(), timeout=10)
    
    print(f"📡 Fetching Cash Market (CM) UDiFF for {date_str}...")
    cm_url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{date_str}_F_0000.csv.zip"
    cm_res = session.get(cm_url, headers=get_nse_headers(), timeout=15)
    
    print(f"📡 Fetching Derivatives (FO) UDiFF for {date_str}...")
    fo_url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{date_str}_F_0000.csv.zip"
    fo_res = session.get(fo_url, headers=get_nse_headers(), timeout=15)
    
    if cm_res.status_code == 200 and fo_res.status_code == 200:
        with zipfile.ZipFile(BytesIO(cm_res.content)) as z:
            cm_df = pd.read_csv(z.open(z.namelist()[0]), low_memory=False)
        with zipfile.ZipFile(BytesIO(fo_res.content)) as z:
            fo_df = pd.read_csv(z.open(z.namelist()[0]), low_memory=False)
        print("✅ Both UDiFF files downloaded successfully!")
        return cm_df, fo_df
    else:
        print(f"❌ Failed. CM Status: {cm_res.status_code} | FO Status: {fo_res.status_code}")
        sys.exit(1)

def get_col(df, possible_names):
    # Helper function to dynamically find column names in case NSE changes them again
    cols = {c.upper(): c for c in df.columns}
    for name in possible_names:
        if name.upper() in cols:
            return cols[name.upper()]
    return None

def run_daily_analysis():
    print(f"🚀 Starting Automated Markup Analysis (+50% Threshold) for {execution_date}...")
    
    cm_df, fo_df = download_udiff_files()
    cm_df.columns = cm_df.columns.str.strip()
    fo_df.columns = fo_df.columns.str.strip()
    
    # --- 1. Process Cash Market (Delivery & Volume) ---
    eq_data = cm_df[cm_df[get_col(cm_df, ['SctySrs', 'SERIES'])] == 'EQ'].copy()
    
    # Dynamic column mapping
    sym_col = get_col(eq_data, ['TckrSymb', 'SYMBOL'])
    deliv_col = get_col(eq_data, ['DlvrblQty', 'DlvrdQty', 'DELIV_QTY'])
    vol_col = get_col(eq_data, ['TtlTradgVol', 'TradQty', 'TTL_TRD_QNTY'])
    
    if not deliv_col:
        print(f"❌ CRITICAL: Could not find Delivery Qty column. Columns available: {eq_data.columns.tolist()}")
        sys.exit(1)
        
    eq_data.rename(columns={sym_col: 'SYMBOL', deliv_col: 'DELIV_QTY', vol_col: 'Total_Volume_Today'}, inplace=True)
    eq_data['DELIV_QTY'] = pd.to_numeric(eq_data['DELIV_QTY'], errors='coerce')
    
    # Identify F&O stocks using the FO file
    fo_sym_col = get_col(fo_df, ['TckrSymb', 'SYMBOL'])
    fo_inst_col = get_col(fo_df, ['FinInstrmTp', 'INSTRUMENT'])
    fo_flags = fo_df[fo_df[fo_inst_col] == 'STF'][fo_sym_col].unique()
    
    deliv_today = eq_data[eq_data['SYMBOL'].isin(fo_flags)].copy()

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
    prev_oi_col = get_col(stf_data, ['PrvsClsgOpnIntrst', 'PrvsOpnIntrst'])
    close_col = get_col(stf_data, ['ClsPric', 'CLOSE'])
    prev_close_col = get_col(stf_data, ['PrvsClsgPric', 'PREV_CLOSE'])
    expiry_col = get_col(stf_data, ['XpryDt', 'EXPIRY_DT'])
    
    stf_data[oi_col] = pd.to_numeric(stf_data[oi_col], errors='coerce').fillna(0)
    stf_data[prev_oi_col] = pd.to_numeric(stf_data[prev_oi_col], errors='coerce').fillna(0)
    
    oi_agg = stf_data.groupby(fo_sym_col)[[prev_oi_col, oi_col]].sum().reset_index()
    oi_agg.rename(columns={prev_oi_col: 'Agg_OI_Yesterday', oi_col: 'Agg_OI_Today'}, inplace=True)
    
    oi_agg['OI_Change_Pct'] = ((oi_agg['Agg_OI_Today'] - oi_agg['Agg_OI_Yesterday']) / oi_agg['Agg_OI_Yesterday'].replace(0, np.nan)) * 100
    oi_agg['OI_Action'] = np.where(oi_agg['OI_Change_Pct'] > 0, 'UP', 'DOWN')

    # Get Near Month Price Action
    stf_data['XpryDt_Parsed'] = pd.to_datetime(stf_data[expiry_col], format='mixed')
    near_month_idx = stf_data.groupby(fo_sym_col)['XpryDt_Parsed'].idxmin()
    near_month_df = stf_data.loc[near_month_idx].copy()

    near_month_df['Price_Change_Pct'] = ((near_month_df[close_col] - near_month_df[prev_close_col]) / near_month_df[prev_close_col]) * 100
    near_month_df['Price_Action'] = np.where(near_month_df[close_col] > near_month_df[prev_close_col], 'UP', 'DOWN')

    # --- 4. Merge & Apply Logic ---
    merged_fo = pd.merge(near_month_df[[fo_sym_col, prev_close_col, close_col, 'Price_Change_Pct', 'Price_Action']], oi_agg, on=fo_sym_col)
    final_df = pd.merge(merged_fo, deliv_today[['SYMBOL', 'Total_Volume_Today', 'DELIV_QTY']], left_on=fo_sym_col, right_on='SYMBOL', how='inner')
    final_df = pd.merge(final_df, dma_20, on='SYMBOL', how='inner')

    def apply_markup_logic(row):
        p_pct = row['Price_Change_Pct']
        o_pct = row['OI_Change_Pct']
        p_act = row['Price_Action']
        o_act = row['OI_Action']
        d_qty_today = row['DELIV_QTY']
        
        conviction_threshold = row['Delivery_Qty_20_DMA'] * 1.50
        
        if abs(p_pct) < 1.0 and abs(o_pct) < 1.0:
            return 'flat/no action'
            
        if p_act == 'UP' and o_act == 'UP':
            return 'High-Conviction Long Buildup' if d_qty_today > conviction_threshold else 'Speculative Long Buildup'
        elif p_act == 'DOWN' and o_act == 'UP':
            return 'High-Conviction Short Buildup' if d_qty_today > conviction_threshold else 'Speculative Short Buildup'
        elif p_act == 'UP' and o_act == 'DOWN':
            return 'High-Conviction Short Covering' if d_qty_today > conviction_threshold else 'Routine Short Covering'
        elif p_act == 'DOWN' and o_act == 'DOWN':
            return 'High-Conviction Long Unwinding' if d_qty_today > conviction_threshold else 'Routine Long Unwinding'
        return 'Consolidation'

    final_df['Markup'] = final_df.apply(apply_markup_logic, axis=1)

    # --- 5. Custom Sectors & Export ---
    try:
        sectors_df = pd.read_csv(SECTOR_FILE)
        sector_map = dict(zip(sectors_df['SYMBOL'].str.strip(), sectors_df['SECTOR'].str.strip()))
    except Exception:
        sector_map = {}
        
    final_df.rename(columns={
        prev_close_col: 'Close_Yesterday', close_col: 'Close_Today', 'DELIV_QTY': 'Deliv_Qty_Today'
    }, inplace=True)
    
    final_df['SYMBOL'] = final_df['SYMBOL'].astype(str).str.strip()
    final_df['SECTOR'] = final_df['SYMBOL'].map(sector_map).fillna('MISCELLANEOUS')
    
    final_df['Price_Change_Pct'] = final_df['Price_Change_Pct'].round(2)
    final_df['OI_Change_Pct'] = final_df['OI_Change_Pct'].round(2)
    final_df['Delivery_Qty_20_DMA'] = final_df['Delivery_Qty_20_DMA'].round(0) 
    
    output_columns = [
        'SYMBOL', 'SECTOR', 'Close_Yesterday', 'Close_Today', 'Price_Change_Pct',
        'Agg_OI_Yesterday', 'Agg_OI_Today', 'OI_Change_Pct',
        'Total_Volume_Today', 'Deliv_Qty_Today', 'Delivery_Qty_20_DMA', 'Markup'
    ]
    
    final_output = final_df[output_columns].sort_values(by=['Markup', 'SYMBOL'])
    
    hc_categories = [
        'High-Conviction Long Buildup', 'High-Conviction Short Buildup', 
        'High-Conviction Short Covering', 'High-Conviction Long Unwinding'
    ]
    
    final_output['Abs_Change'] = final_output['Price_Change_Pct'].abs()
    summary_dfs = [final_output[final_output['Markup'] == cat].sort_values(by='Abs_Change', ascending=False).head(5) for cat in hc_categories if not final_output[final_output['Markup'] == cat].empty]
    final_output.drop(columns=['Abs_Change'], inplace=True)
    
    summary_final = pd.concat(summary_dfs).drop(columns=['Abs_Change']) if summary_dfs else pd.DataFrame(columns=output_columns)
        
    excel_filename = f"FO_Markup_Qty_Report_{date_str}.xlsx"
    
    with pd.ExcelWriter(excel_filename, engine='openpyxl') as writer:
        final_output.to_excel(writer, sheet_name='Full Analysis', index=False)
        summary_final.to_excel(writer, sheet_name='HC Summary', index=False)
            
    print(f"🎯 Analysis complete! Excel Workbook saved as: {excel_filename}")

if __name__ == "__main__":
    run_daily_analysis()
