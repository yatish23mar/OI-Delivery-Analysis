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
# SETUP & TIME (PRODUCTION MODE)
# ---------------------------------------------------------
ist = pytz.timezone('Asia/Kolkata')
today_ist = datetime.now(ist)

# The new 2026 UDiFF format requires YYYYMMDD
date_str = today_ist.strftime('%Y%m%d') 
execution_date = today_ist.strftime('%Y-%m-%d')

DB_FILE = "master_delivery_qty_database.csv"
SECTOR_FILE = "custom_sector_mapping.csv"

def get_nse_headers():
    return {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9',
        'Referer': 'https://www.nseindia.com/'
    }

def download_udiff_bhavcopy():
    # 1. Weekend Protection
    if today_ist.weekday() >= 5: # 5 is Saturday, 6 is Sunday
        print("🛑 It is the weekend. The NSE is closed. Shutting down script cleanly.")
        sys.exit(0)

    print(f"📡 Fetching NSE UDiFF Bhavcopy for {date_str}...")
    
    try:
        session = requests.Session()
        # Ping homepage to grab cookies (Timeout prevents infinite hangs)
        session.get('https://www.nseindia.com', headers=get_nse_headers(), timeout=10)
        
        # 2. Updated 2026 UDiFF URL Format
        url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{date_str}_F_0000.csv.zip"
        
        response = session.get(url, headers=get_nse_headers(), timeout=15)
        
        if response.status_code == 200:
            with zipfile.ZipFile(BytesIO(response.content)) as z:
                csv_filename = z.namelist()[0]
                with z.open(csv_filename) as f:
                    df = pd.read_csv(f, low_memory=False)
            print("✅ Download successful!")
            return df
        else:
            print(f"❌ Failed to download. Status: {response.status_code}. NSE may not have uploaded it yet.")
            sys.exit(1)
            
    except requests.exceptions.Timeout:
        print("❌ Connection Timed Out. The NSE firewall blocked the GitHub IP address.")
        sys.exit(1)
    except Exception as e:
        print(f"❌ Unexpected Error: {e}")
        sys.exit(1)

def run_daily_analysis():
    print(f"🚀 Starting Automated Markup Analysis (+50% Threshold) for {execution_date}...")
    
    # 1. Fetch Today's Market Data
    market_data = download_udiff_bhavcopy()
    if market_data is None:
        return
        
    market_data.columns = market_data.columns.str.strip()
    
    # Filter for Equity (EQ) and extract Delivery Qty
    eq_data = market_data[market_data['SctySrs'] == 'EQ'].copy()
    eq_data.rename(columns={'TckrSymb': 'SYMBOL', 'DlvrdQty': 'DELIV_QTY', 'TradQty': 'Total_Volume_Today'}, inplace=True)
    eq_data['DELIV_QTY'] = pd.to_numeric(eq_data['DELIV_QTY'], errors='coerce')
    
    # Filter for F&O Stocks (Stocks that have derivatives)
    fo_flags = market_data[market_data['FinInstrmTp'] == 'STF']['TckrSymb'].unique()
    deliv_today = eq_data[eq_data['SYMBOL'].isin(fo_flags)].copy()

    # 2. Load & Clean Master Quantity Database
    if os.path.exists(DB_FILE):
        master_db = pd.read_csv(DB_FILE)
    else:
        print(f"❌ CRITICAL ERROR: {DB_FILE} not found in the repository.")
        sys.exit(1)

    # 3. Calculate 20-DMA (Quantity) & Update Database
    historical_db = master_db[master_db['DATE'] < execution_date].sort_values(by=['SYMBOL', 'DATE'])
    dma_20 = historical_db.groupby('SYMBOL').tail(20).groupby('SYMBOL')['DELIV_QTY'].mean().reset_index()
    dma_20.rename(columns={'DELIV_QTY': 'Delivery_Qty_20_DMA'}, inplace=True)

    # Append today's quantities (idempotent: prevents duplicate rows if run twice)
    new_delivery_records = deliv_today[['SYMBOL', 'DELIV_QTY']].copy()
    new_delivery_records['DATE'] = execution_date
    
    master_db = master_db[master_db['DATE'] != execution_date] 
    master_db = pd.concat([master_db, new_delivery_records], ignore_index=True)
    master_db.to_csv(DB_FILE, index=False)
    print("💾 Updated Master Database saved locally for GitHub Action commit.")

    # 4. Process F&O Open Interest and Price Data
    stf_data = market_data[market_data['FinInstrmTp'] == 'STF'].copy()
    
    stf_data['OpnIntrst'] = pd.to_numeric(stf_data['OpnIntrst'], errors='coerce').fillna(0)
    stf_data['PrvsClsgOpnIntrst'] = pd.to_numeric(stf_data['PrvsClsgOpnIntrst'], errors='coerce').fillna(0)
    
    oi_agg = stf_data.groupby('TckrSymb')[['PrvsClsgOpnIntrst', 'OpnIntrst']].sum().reset_index()
    oi_agg.rename(columns={'PrvsClsgOpnIntrst': 'Agg_OI_Yesterday', 'OpnIntrst': 'Agg_OI_Today'}, inplace=True)
    
    oi_agg['OI_Change_Pct'] = ((oi_agg['Agg_OI_Today'] - oi_agg['Agg_OI_Yesterday']) / oi_agg['Agg_OI_Yesterday'].replace(0, np.nan)) * 100
    oi_agg['OI_Action'] = np.where(oi_agg['OI_Change_Pct'] > 0, 'UP', 'DOWN')

    # Get Near Month Price Action
    stf_data['XpryDt_Parsed'] = pd.to_datetime(stf_data['XpryDt'], format='mixed')
    near_month_idx = stf_data.groupby('TckrSymb')['XpryDt_Parsed'].idxmin()
    near_month_df = stf_data.loc[near_month_idx].copy()

    near_month_df['Price_Change_Pct'] = ((near_month_df['ClsPric'] - near_month_df['PrvsClsgPric']) / near_month_df['PrvsClsgPric']) * 100
    near_month_df['Price_Action'] = np.where(near_month_df['ClsPric'] > near_month_df['PrvsClsgPric'], 'UP', 'DOWN')

    # Merge Market Data with Quantity DMA
    merged_fo = pd.merge(near_month_df[['TckrSymb', 'PrvsClsgPric', 'ClsPric', 'Price_Change_Pct', 'Price_Action']], oi_agg, on='TckrSymb')
    final_df = pd.merge(merged_fo, deliv_today[['SYMBOL', 'Total_Volume_Today', 'DELIV_QTY']], left_on='TckrSymb', right_on='SYMBOL', how='inner')
    final_df = pd.merge(final_df, dma_20, on='SYMBOL', how='inner')

    # 5. Apply Markup Logic (+50% Quantity Breakout)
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

    # 6. Apply Custom Sectors
    try:
        sectors_df = pd.read_csv(SECTOR_FILE)
        sector_map = dict(zip(sectors_df['SYMBOL'].str.strip(), sectors_df['SECTOR'].str.strip()))
    except Exception as e:
        print(f"⚠️ Could not load {SECTOR_FILE}. Defaulting to MISCELLANEOUS.")
        sector_map = {}
        
    final_df.rename(columns={
        'PrvsClsgPric': 'Close_Yesterday', 'ClsPric': 'Close_Today', 'DELIV_QTY': 'Deliv_Qty_Today'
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
    
    # 7. Generate High-Conviction Summary Sheet
    hc_categories = [
        'High-Conviction Long Buildup', 'High-Conviction Short Buildup', 
        'High-Conviction Short Covering', 'High-Conviction Long Unwinding'
    ]
    
    final_output['Abs_Change'] = final_output['Price_Change_Pct'].abs()
    summary_dfs = [final_output[final_output['Markup'] == cat].sort_values(by='Abs_Change', ascending=False).head(5) for cat in hc_categories if not final_output[final_output['Markup'] == cat].empty]
    final_output.drop(columns=['Abs_Change'], inplace=True)
    
    summary_final = pd.concat(summary_dfs).drop(columns=['Abs_Change']) if summary_dfs else pd.DataFrame(columns=output_columns)
        
    excel_filename = f"FO_Markup_Qty_Report_{today_ist.strftime('%Y%m%d')}.xlsx"
    
    with pd.ExcelWriter(excel_filename, engine='openpyxl') as writer:
        final_output.to_excel(writer, sheet_name='Full Analysis', index=False)
        summary_final.to_excel(writer, sheet_name='HC Summary', index=False)
            
    print(f"🎯 Analysis complete! Excel Workbook saved as: {excel_filename}")

if __name__ == "__main__":
    run_daily_analysis()
