import pandas as pd
import numpy as np
import os
import requests
from io import BytesIO
import zipfile
from datetime import datetime
import pytz
import traceback
import sys

# ---------------------------------------------------------
# SETUP & TIME (TEST MODE FOR FRIDAY, NOV 27)
# ---------------------------------------------------------
ist = pytz.timezone('Asia/Kolkata')
today_ist = datetime.now(ist)

# Hardcoded for Friday Testing
date_str_udiff = '20261127'
date_str_deliv = '27112026'
execution_date = '2026-11-27'

DB_FILE = "master_delivery_qty_database.csv"
SECTOR_FILE = "custom_sector_mapping.csv"
excel_filename = f"FO_Markup_Qty_Report_{date_str_udiff}.xlsx"

def write_error_excel(error_msg):
    """Failsafe: Guarantees an Excel artifact is always generated for debugging."""
    print(f"⚠️ Triggering Error Excel Output: {error_msg}")
    df = pd.DataFrame({'PIPELINE_ERROR_LOG': [error_msg]})
    error_filename = f"FO_Markup_ERROR_LOG_{date_str_udiff}.xlsx"
    df.to_excel(error_filename, index=False)
    sys.exit(0) 

def get_nse_headers():
    return {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': '*/*',
        'Accept-Language': 'en-US,en;q=0.9',
        'Referer': 'https://www.nseindia.com/'
    }

def get_col(df, possible_names):
    """Dynamically finds the correct column regardless of NSE naming tweaks."""
    cols = {c.upper().strip(): c for c in df.columns}
    for name in possible_names:
        if name.upper() in cols:
            return cols[name.upper()]
    return None

def run_daily_analysis():
    try:
        print(f"🚀 Starting Bulletproof Automation for {execution_date}...")
        
        # if today_ist.weekday() >= 5:
        #     write_error_excel("Weekend Block Active: The NSE is closed.")
        
        # --- 1. Fetch Files ---
        session = requests.Session()
        try:
            session.get('https://www.nseindia.com', headers=get_nse_headers(), timeout=10)
        except Exception:
            write_error_excel("Failed to ping NSE homepage. GitHub IP might be firewalled.")

        fo_url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{date_str_udiff}_F_0000.csv.zip"
        deliv_url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{date_str_deliv}.csv"

        print("📡 Fetching FO UDiFF...")
        fo_res = session.get(fo_url, headers=get_nse_headers(), timeout=15)
        if fo_res.status_code != 200:
            write_error_excel(f"FO UDiFF Download Failed. HTTP Status: {fo_res.status_code}")

        print("📡 Fetching Delivery Data...")
        deliv_res = session.get(deliv_url, headers=get_nse_headers(), timeout=15)
        if deliv_res.status_code != 200:
            write_error_excel(f"Delivery Data Download Failed. HTTP Status: {deliv_res.status_code}")

        # --- 2. Extract Data ---
        with zipfile.ZipFile(BytesIO(fo_res.content)) as z:
            fo_df = pd.read_csv(z.open(z.namelist()[0]), low_memory=False)
        deliv_file_df = pd.read_csv(BytesIO(deliv_res.content))

        fo_df.columns = fo_df.columns.str.strip()
        deliv_file_df.columns = deliv_file_df.columns.str.strip()

        # --- 3. Process Delivery Data ---
        series_col = get_col(deliv_file_df, ['SERIES'])
        if not series_col:
             write_error_excel(f"Delivery CSV missing 'SERIES' column. Found: {deliv_file_df.columns.tolist()}")
             
        deliv_eq = deliv_file_df[deliv_file_df[series_col].str.strip() == 'EQ'].copy()
        
        deliv_col = get_col(deliv_eq, ['DELIV_QTY', 'DELIV_PER'])
        vol_col = get_col(deliv_eq, ['TTL_TRD_QNTY', 'TRD_QTY'])
        sym_col_cash = get_col(deliv_eq, ['SYMBOL'])
        
        if not deliv_col or not vol_col or not sym_col_cash:
            write_error_excel(f"Delivery CSV missing qty cols. Found: {deliv_eq.columns.tolist()}")
            
        deliv_eq.rename(columns={sym_col_cash: 'SYMBOL', deliv_col: 'DELIV_QTY', vol_col: 'Total_Volume_Today'}, inplace=True)
        deliv_eq['DELIV_QTY'] = pd.to_numeric(deliv_eq['DELIV_QTY'], errors='coerce')
        deliv_eq['Total_Volume_Today'] = pd.to_numeric(deliv_eq['Total_Volume_Today'], errors='coerce')
        
        fo_sym_col = get_col(fo_df, ['TckrSymb', 'SYMBOL'])
        fo_inst_col = get_col(fo_df, ['FinInstrmTp', 'INSTRUMENT'])
        
        if not fo_inst_col or not fo_sym_col:
             write_error_excel(f"FO CSV missing instrument cols. Found: {fo_df.columns.tolist()}")

        fo_flags = fo_df[fo_df[fo_inst_col] == 'STF'][fo_sym_col].unique()
        deliv_today = deliv_eq[deliv_eq['SYMBOL'].isin(fo_flags)].copy()

        # --- 4. Database Memory ---
        if not os.path.exists(DB_FILE):
            write_error_excel(f"CRITICAL: {DB_FILE} not found in the GitHub repo.")

        master_db = pd.read_csv(DB_FILE)
        historical_db = master_db[master_db['DATE'] < execution_date].sort_values(by=['SYMBOL', 'DATE'])
        dma_20 = historical_db.groupby('SYMBOL').tail(20).groupby('SYMBOL')['DELIV_QTY'].mean().reset_index()
        dma_20.rename(columns={'DELIV_QTY': 'Delivery_Qty_20_DMA'}, inplace=True)

        new_delivery_records = deliv_today[['SYMBOL', 'DELIV_QTY']].copy()
        new_delivery_records['DATE'] = execution_date
        
        master_db = master_db[master_db['DATE'] != execution_date] 
        master_db = pd.concat([master_db, new_delivery_records], ignore_index=True)
        master_db.to_csv(DB_FILE, index=False)

        # --- 5. F&O Data (FIXED DYNAMIC COLUMNS) ---
        stf_data = fo_df[fo_df[fo_inst_col] == 'STF'].copy()
        
        oi_col = get_col(stf_data, ['OpnIntrst', 'OPEN_INT'])
        prev_oi_col = get_col(stf_data, ['PrvsClsgOpnIntrst', 'PrvsOpnIntrst'])
        close_col = get_col(stf_data, ['ClsPric', 'CLOSE'])
        prev_close_col = get_col(stf_data, ['PrvsClsgPric', 'PREV_CLOSE'])
        expiry_col = get_col(stf_data, ['XpryDt', 'EXPIRY_DT'])
        
        if not prev_oi_col or not oi_col:
            write_error_excel(f"FO CSV missing Open Interest columns. Found: {stf_data.columns.tolist()}")
            
        stf_data[oi_col] = pd.to_numeric(stf_data[oi_col], errors='coerce').fillna(0)
        stf_data[prev_oi_col] = pd.to_numeric(stf_data[prev_oi_col], errors='coerce').fillna(0)
        
        oi_agg = stf_data.groupby(fo_sym_col)[[prev_oi_col, oi_col]].sum().reset_index()
        oi_agg.rename(columns={prev_oi_col: 'Agg_OI_Yesterday', oi_col: 'Agg_OI_Today'}, inplace=True)
        
        oi_agg['OI_Change_Pct'] = ((oi_agg['Agg_OI_Today'] - oi_agg['Agg_OI_Yesterday']) / oi_agg['Agg_OI_Yesterday'].replace(0, np.nan)) * 100
        oi_agg['OI_Action'] = np.where(oi_agg['OI_Change_Pct'] > 0, 'UP', 'DOWN')

        stf_data['XpryDt_Parsed'] = pd.to_datetime(stf_data[expiry_col], format='mixed')
        near_month_idx = stf_data.groupby(fo_sym_col)['XpryDt_Parsed'].idxmin()
        near_month_df = stf_data.loc[near_month_idx].copy()

        near_month_df['Price_Change_Pct'] = ((near_month_df[close_col] - near_month_df[prev_close_col]) / near_month_df[prev_close_col]) * 100
        near_month_df['Price_Action'] = np.where(near_month_df[close_col] > near_month_df[prev_close_col], 'UP', 'DOWN')

        # --- 6. Merge & Export ---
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
            
        with pd.ExcelWriter(excel_filename, engine='openpyxl') as writer:
            final_output.to_excel(writer, sheet_name='Full Analysis', index=False)
            summary_final.to_excel(writer, sheet_name='HC Summary', index=False)
                
        print(f"🎯 Analysis complete! Excel Workbook saved as: {excel_filename}")

    except Exception as e:
        error_trace = traceback.format_exc()
        write_error_excel(f"FATAL PYTHON CRASH:\n{error_trace}")

if __name__ == "__main__":
    run_daily_analysis()
