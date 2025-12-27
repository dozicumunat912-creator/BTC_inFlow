import streamlit as st
import pandas as pd
import sqlite3
import plotly.graph_objects as go
from datetime import datetime, timedelta
import ccxt
from plotly.subplots import make_subplots
import numpy as np
import json
import requests
from streamlit_autorefresh import st_autorefresh
import streamlit.components.v1 as components

st.set_page_config(page_title="Crypto Inflow Dashboard V2", layout="wide")

# --- CLIPBOARD/SECURE CONTEXT CHECK ---
# Browsers block clipboard access on insecure origins (like http://0.0.0.0).
# We inject JS to check this and warn the user.
st.markdown(
    """
    <script>
    if (!window.isSecureContext && window.location.hostname !== 'localhost' && window.location.hostname !== '127.0.0.1') {
        const warning = document.createElement('div');
        warning.style.padding = '1rem';
        warning.style.backgroundColor = '#FF4B4B';
        warning.style.color = 'white';
        warning.style.textAlign = 'center';
        warning.style.fontWeight = 'bold';
        warning.style.position = 'fixed';
        warning.style.top = '0';
        warning.style.left = '0';
        warning.style.width = '100%';
        warning.style.zIndex = '999999';
        warning.innerHTML = '⚠️ Clipboard/Screenshots Disabled! You are accessing via an insecure origin (' + window.location.hostname + ').<br>Please use <b><a href="http://localhost:8501" style="color: yellow;">http://localhost:8501</a></b> to enable clipboard features.';
        document.body.prepend(warning);
    }
    </script>
    """,
    unsafe_allow_html=True
)

# Database setup
DB_FILE = "inflows.db"

# --- DATA LOADING & PROCESSING ---
@st.cache_data(ttl=60)
def load_and_process_data(start_dt, end_dt, resample_freq='1min'):
    conn = sqlite3.connect(DB_FILE)
    
    # optimize: filter by date in SQL
    query = "SELECT * FROM inflows WHERE timestamp >= ? AND timestamp <= ?"
    
    # Ensure params are strings matches DB format (simple ISO mostly works)
    # The DB has +00:00, so we should ideally match that, but lexicographical generic comparison works
    # if we are consistent.
    s_str = str(start_dt)
    e_str = str(end_dt)
    
    df = pd.read_sql_query(query, conn, params=(s_str, e_str))
    conn.close()
    
    if df.empty:
        return pd.DataFrame(), pd.DataFrame()
        
    df['timestamp'] = pd.to_datetime(df['timestamp'], format='mixed', utc=True).dt.tz_localize(None)
    
    # Extra safety filter if SQL didn't catch edge cases perfectly
    mask = (df['timestamp'] >= start_dt) & (df['timestamp'] <= end_dt)
    df = df.loc[mask].copy()
    if df.empty:
        return pd.DataFrame(), pd.DataFrame()
    # 1. RESAMPLE TO CANDLES
    df_hourly = df.set_index('timestamp').groupby([pd.Grouper(freq=resample_freq), 'currency'])['amount_usd'].sum().unstack(fill_value=0)
    
    # 1.5 ALIGN TIMESTAMPS: Fill gaps to match full requested range (like Price chart)
    full_idx = pd.date_range(start=start_dt, end=end_dt, freq=resample_freq)
    df_hourly = df_hourly.reindex(full_idx, fill_value=0)
    df_hourly.index.name = 'timestamp' # Restore name
    
    if 'BTC' not in df_hourly.columns: df_hourly['BTC'] = 0.0
    # 2. CALCULATE NET FLOW DELTA (Just BTC Volume for now, or maintain structure)
    df_hourly['total_volume'] = df_hourly['BTC']
    return df, df_hourly

@st.cache_data(ttl=300)
def fetch_btc_price_analysis(start_dt, end_dt, interval='1m'):
    """
    Fetches OHLCV data from Binance via CCXT.
    Optimized to minimize calls.
    """
    try:
        # Use public API via CCXT (no keys needed for public data)
        exchange = ccxt.binance({'enableRateLimit': True})
        
        # Buffer start time slightly to ensure coverage or indicators
        since = int((start_dt - timedelta(minutes=60)).timestamp() * 1000)
        end_ts = int(end_dt.timestamp() * 1000)
        
        all_ohlcv = []
        
        # Limit loop to preventing infinite hanging
        # 1000 candles * 5m = 5000 mins ~ 3.5 days per call.
        # Should be fast for 1-7 days.
        while True:
            ohlcv = exchange.fetch_ohlcv('BTC/USDT', interval, since=since, limit=1000)
            if not ohlcv:
                break
            
            all_ohlcv.extend(ohlcv)
            last_ts = ohlcv[-1][0]
            
            if last_ts >= end_ts or len(ohlcv) < 1000:
                break
                
            since = last_ts + 1 # Next ms
            
        if not all_ohlcv:
            return pd.DataFrame()
            
        columns = ['timestamp', 'open', 'high', 'low', 'close', 'volume']
        df = pd.DataFrame(all_ohlcv, columns=columns)
        df['timestamp'] = pd.to_datetime(df['timestamp'], unit='ms')
        df.set_index('timestamp', inplace=True)
        
        # Filter exact range
        mask = (df.index >= start_dt) & (df.index <= end_dt)
        return df.loc[mask]
        
    except Exception as e:
        print(f"Price Fetch Error: {e}")
        return pd.DataFrame()


def render_sync_chart_js(price_df, inflow_df, rolling_window):
    """
    Generates HTML/JS for Two Lightweight Charts (Price + Inflow) synced together.
    """
    if price_df.empty or inflow_df.empty:
        st.warning("Waiting for data to sync...")
        return

    # Prepare JSON Data
    # 1. Price Data (Candlesticks)
    # Format: { time: 'yyyy-mm-dd', open: x, high: x, low: x, close: x }
    # Using unix timestamp (seconds) is robust for intraday
    
    price_data = []
    for ts, row in price_df.iterrows():
        t_val = int(ts.timestamp()) # Unix seconds
        price_data.append({
            "time": t_val,
            "open": row['open'],
            "high": row['high'],
            "low": row['low'],
            "close": row['close']
        })
        
    # 2. Inflow Data (Line) + Lagged (Line)
    # inflow_df has 'rolling_btc' and 'lagged_1h'
    # We need to ensure we align with Price timestamps or handle separate ones?
    # Lightweight charts handles distinct time axes, but best if aligned.
    
    inflow_data = []
    lagged_data = []
    
    # We iterate inflow_df. Ensure 'rolling_btc' and 'lagged_1h' exist
    # Resample might match price interval approx.
    
    for ts, row in inflow_df.iterrows():
        t_val = int(ts.timestamp())
        val = row.get('rolling_btc', 0)
        lag = row.get('lagged_1h', 0)
        
        # Clean weird values
        if pd.isna(val): val = 0
        if pd.isna(lag): lag = 0
            
        inflow_data.append({"time": t_val, "value": val})
        lagged_data.append({"time": t_val, "value": lag})

    # Convert to JSON strings
    p_json = json.dumps(price_data)
    i_json = json.dumps(inflow_data)
    l_json = json.dumps(lagged_data)
    
    chart_height = 800 # Total height combined
    
    html_code = f"""
    <!DOCTYPE html>
    <html>
    <head>
    <script src="https://unpkg.com/lightweight-charts@4.1.1/dist/lightweight-charts.standalone.production.js"></script>
    <style>
        body {{ margin: 0; padding: 0; background-color: #131722; color: white; font-family: sans-serif; overflow: hidden; }}
        .container {{ display: flex; flex-direction: column; gap: 4px; height: 100vh; }}
        #chart_price {{ flex: 1; width: 100%; position: relative; }}
        #chart_inflow {{ flex: 1; width: 100%; position: relative; }}
        .legend {{ position: absolute; z-index: 10; top: 12px; left: 12px; font-size: 14px; pointer-events: none; text-shadow: 1px 1px 2px black; }}
        #error_log {{ position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%); color: red; font-size: 16px; background: rgba(0,0,0,0.8); padding: 20px; display: none; z-index: 1000; }}
    </style>
    </head>
    <body>
    <div id="error_log"></div>
    <div class="container">
        <div style="position: relative; height: 100%; flex: 1;">
            <div id="chart_price" style="height: 100%"></div>
            <div class="legend" style="color: #AC64FF">BTC Price (USDT)</div>
        </div>
        <div style="position: relative; height: 100%; flex: 1;">
            <div id="chart_inflow" style="height: 100%"></div>
            <div class="legend" style="color: #EF553B">Net Inflow ({rolling_window}m) vs 1h Lagged</div>
        </div>
    </div>

    <script>
        window.onerror = function(msg, url, lineNo, columnNo, error) {{
            const div = document.getElementById('error_log');
            div.style.display = 'block';
            div.innerHTML = `<h3>JS Error</h3><p>${{msg}}</p><p>Line: ${{lineNo}}</p>`;
            return false;
        }};

        try {{
            // Ensure data is valid JSON-compatible objects
            // Replaces python NaNs if any slipped through
            const pData = {p_json} || [];
            const iData = {i_json} || [];
            const lData = {l_json} || [];
            
            if (!pData.length && !iData.length) {{
                throw new Error("No Data Available");
            }}

            // --- CHART 1: PRICE ---
            const chartP = LightweightCharts.createChart(document.getElementById('chart_price'), {{
                layout: {{ background: {{ color: '#131722' }}, textColor: '#D9D9D9' }},
                grid: {{ vertLines: {{ color: '#2B2B43' }}, horzLines: {{ color: '#2B2B43' }} }},
                crosshair: {{ mode: LightweightCharts.CrosshairMode.Normal }},
                timeScale: {{ timeVisible: true, secondsVisible: false }},
                rightPriceScale: {{ visible: true, minimumWidth: 100 }},
                handleScroll: {{ vertTouchDrag: false, pressedMouseMove: true, horzTouchDrag: true, mouseWheel: true }},
                handleScale: {{ axisPressedMouseMove: true, mouseWheel: true, pinch: true }}, 
            }});
            
            const candleSeries = chartP.addCandlestickSeries({{
                upColor: '#26a69a', downColor: '#ef5350', borderVisible: false, wickUpColor: '#26a69a', wickDownColor: '#ef5350'
            }});
            candleSeries.setData(pData);

            // --- CHART 2: INFLOW ---
            const chartI = LightweightCharts.createChart(document.getElementById('chart_inflow'), {{
                layout: {{ background: {{ color: '#131722' }}, textColor: '#D9D9D9' }},
                grid: {{ vertLines: {{ color: '#2B2B43' }}, horzLines: {{ color: '#2B2B43' }} }},
                crosshair: {{ mode: LightweightCharts.CrosshairMode.Normal }},
                timeScale: {{ timeVisible: true, secondsVisible: false }},
                rightPriceScale: {{ visible: true, minimumWidth: 100 }},
            }});

            // Inflow Line (Red/Orange)
            const inflowSeries = chartI.addLineSeries({{
                color: '#EF553B', lineWidth: 2,
                priceScaleId: 'right'
            }});
            
            // Clean Inflow Data - ensure no nulls in value if strict
            inflowSeries.setData(iData);
            
            // Lagged Line (Yellow Dotted)
            const laggedSeries = chartI.addLineSeries({{
                color: '#FFEB3B', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Dotted,
                priceScaleId: 'right'
            }});
            laggedSeries.setData(lData);

            // --- SYNC LOGIC ---
            function syncCharts(c1, c2) {{
                let isSyncing = false;
                
                c1.timeScale().subscribeVisibleLogicalRangeChange(range => {{
                    if (isSyncing) return;
                    isSyncing = true;
                    c2.timeScale().setVisibleLogicalRange(range);
                    isSyncing = false;
                }});
                
                c2.timeScale().subscribeVisibleLogicalRangeChange(range => {{
                    if (isSyncing) return;
                    isSyncing = true;
                    c1.timeScale().setVisibleLogicalRange(range);
                    isSyncing = false;
                }});
            }}
            
            syncCharts(chartP, chartI);
            
            // Auto-Fit
            // Force fit to show some data
            chartP.timeScale().fitContent();
            
        }} catch (err) {{
            document.getElementById('error_log').style.display = 'block';
            document.getElementById('error_log').innerHTML = `<h3>Init Error</h3><p>${{err.message}}</p>`;
        }}
    </script>
    </body>
    </html>
    """
    components.html(html_code, height=chart_height, scrolling=False)



# --- UI SETUP ---
def get_ngrok_url():
    try:
        response = requests.get("http://127.0.0.1:4040/api/tunnels", timeout=1)
        if response.status_code == 200:
            data = response.json()
            tunnels = data.get('tunnels', [])
            if tunnels:
                for tunnel in tunnels:
                    if tunnel.get('proto') == 'https':
                        return tunnel.get('public_url')
    except Exception:
        pass
    return None

st.title(f"BTC Inflow vs Price Action (V2)")
# Initialize Webhook URL (Internal)
current_url = get_ngrok_url()  
if not current_url: current_url = None
st.markdown("""
> **Hypothesis**: Significant BTC inflows to exchanges indicate potential selling pressure (Bearish).
""")
st.sidebar.header("Chart Settings")
with st.sidebar.expander("👁️ Chart Visibility", expanded=True):
    show_inflow = st.checkbox("Show Inflow Volume", value=True)


st.sidebar.markdown("---")
# Cleaned up duplicate headers and empty logic blocks


st.sidebar.markdown("---")

# Validating Webhook URL (moved to bottom, logic kept)
# We will render this at the end of the script in the sidebar


timeframe_label = st.sidebar.selectbox("Timeframe", ["1 Minute", "5 Minutes"], index=1)
if timeframe_label == "1 Minute":
    resample_freq = "1min"; api_interval = "1m"; tf_short = "1m"
else:
    resample_freq = "5min"; api_interval = "5m"; tf_short = "5m"

# Inflow Rolling Window Control
inflow_rolling_window = st.sidebar.slider("Inflow Rolling Window (m)", 1, 60, 5, help="Sum BTC inflow over this many minutes.")

refresh_enabled = st.sidebar.checkbox("Enable Live Updates (5m)", value=True)
if refresh_enabled:
    count = st_autorefresh(interval=300 * 1000, key="datarefresh")
date_range = st.sidebar.date_input("Analysis Range", [datetime.now() - timedelta(days=1), datetime.now()])
if len(date_range) == 2:
    start_date, end_date = date_range
    start_dt = datetime.combine(start_date, datetime.min.time())
    end_dt = datetime.combine(end_date, datetime.max.time())
    
    days_range = (end_dt - start_dt).days
    if timeframe_label == "1 Minute" and days_range > 7:
        st.warning("Note: 1-minute price data might be slow to fetch for long ranges.")
    if timeframe_label == "5 Minutes" and days_range > 60:
         st.warning("Note: 5-minute price data is limited to ~60 days.")
    with st.spinner('Crunching numbers...'):
        raw_df, hourly_df = load_and_process_data(start_dt, end_dt, resample_freq=resample_freq)

    # --- REMOVED STRATEGY SECTION ---

    # --- SIMPLIFIED CHART LOGIC ---
    # No price fetching, no joining. Just Hourly DF.
    
    if hourly_df.empty:
        hourly_df = pd.DataFrame(columns=['BTC']) 
    
    # Prepare Data directly from hourly_df
    # We use hourly_df as the base.
    chart_df = hourly_df.copy()
    chart_df = chart_df.sort_index()
    chart_df['rolling_btc'] = chart_df['BTC'].rolling(f'{inflow_rolling_window}min').sum()
    
    btc_sum = chart_df['BTC'].sum()
    
    c1, c2 = st.columns(2)
    c1.metric("Net BTC Inflow", f"${btc_sum:,.0f}", f"Interval: {resample_freq}", delta_color="inverse")
    c2.caption("Price Data Disabled (Using TradingView Widget Only)")

    # --- UNIFIED SYNCED CHART ---
    # Fetch Price Data for Sync
    with st.spinner('Syncing Market Data...'):
        price_df = fetch_btc_price_analysis(start_dt, end_dt, interval=api_interval)
        
    if price_df.empty:
        st.warning("Could not fetch Price Data. Showing Inflow Only.")
    else:
        # Prepare Inflow Data for Chart (Align with Price?)
        # We have hourly_df (5m/1m).
        chart_df = hourly_df.copy().sort_index()
        chart_df['rolling_btc'] = chart_df['BTC'].rolling(f'{inflow_rolling_window}min').sum()
        chart_df['lagged_1h'] = chart_df['BTC'].rolling('60min', min_periods=1).sum().shift(1)
        
        # DEBUG PRINTS
        # st.write(f"Price Records: {len(price_df)}")
        # st.write(f"Inflow Records: {len(chart_df)}")
        # st.write(price_df.head(1))
        
        # Render Sync Component
        st.markdown("### 📊 Synced Analysis (Price + Inflow)")
        render_sync_chart_js(price_df, chart_df, inflow_rolling_window)
    
    # Show Metrics Below
    btc_sum = chart_df['BTC'].sum()
    c1, c2 = st.columns(2)
    c1.metric("Net BTC Inflow", f"${btc_sum:,.0f}", f"Interval: {resample_freq}", delta_color="inverse")
    c2.caption("Charts are actively synced. Scroll one to move the other.")




    st.markdown("### Recent Webhook Logs")
    
    try:
        conn = sqlite3.connect(DB_FILE)
        logs_df = pd.read_sql_query("SELECT timestamp, currency, amount_usd, destination, raw_data FROM inflows ORDER BY timestamp DESC LIMIT 1000", conn)
        conn.close()
        
        if not logs_df.empty:
            btc_df = logs_df[logs_df['currency'] == 'BTC']
            st.markdown("---")
            
            st.subheader(":red[BTC Inflows]")
            if not btc_df.empty:
                now_utc = datetime.utcnow()
                for index, row in btc_df.iloc[:20].iterrows():
                    ts = pd.to_datetime(row['timestamp'])
                    if ts.tzinfo is not None:
                        ts = ts.tz_convert(None) 
                    
                    diff = now_utc - ts
                    
                    if diff < timedelta(hours=24):
                        total_seconds = int(diff.total_seconds())
                        hours = total_seconds // 3600
                        minutes = (total_seconds % 3600) // 60
                        
                        if hours > 0:
                            time_str = f"{hours}h {minutes}m ago"
                        else:
                            time_str = f"{minutes}m ago"
                    else:
                        time_str = ts.strftime('%H:%M:%S | %Y-%m-%d')
                        
                    summary = f"{time_str} | ${row['amount_usd']:,.0f} | -> {row['destination']}"
                    with st.expander(f":red[(BTC)] {summary}"):
                         try:
                             parsed = json.loads(row['raw_data'])
                             st.json(parsed)
                         except:
                             st.code(row['raw_data'], language='text')
            else: st.info("No BTC Inflows yet.")
        else:
            st.info("No logs found yet.")
            
    except Exception as e:
        st.error(f"Error loading logs: {e}")
    st.markdown("### Skipped / Ignored Alerts")
    try:
        conn = sqlite3.connect(DB_FILE)
        skipped_df = pd.read_sql_query("SELECT timestamp, reason, raw_data FROM skipped_inflows ORDER BY timestamp DESC LIMIT 100", conn)
        conn.close()
        if not skipped_df.empty:
            for index, row in skipped_df.iloc[:10].iterrows():
                ts_str = pd.to_datetime(row['timestamp']).strftime('%H:%M:%S')
                with st.expander(f"{ts_str} | Reason: {row['reason']}"):
                    try:
                        parsed = json.loads(row['raw_data'])
                        st.json(parsed)
                    except:
                        st.code(row['raw_data'], language='text')
        else:
            st.info("No skipped alerts recorded.")
    except Exception as e:
        if "no such table" in str(e): st.info("Initializing...")
        else: st.error(f"Error loading skipped logs: {e}")
else:
    st.info("Select a date range to begin.")

# Always show sidebar status (moved outside conditional)
# --- SIDEBAR FOOTER (Models Status) ---
st.sidebar.markdown("---")
st.sidebar.markdown("**System Status**")

# Moved Webhook Config Here
st.sidebar.markdown("**[Config] Webhook Configuration**")
if current_url and "ngrok" in current_url: # basic check if we detected ngrok
    st.sidebar.success("[OK] Ngrok Detected")
else:
    # If we didn't detect ngrok, we might want to allow input here?
    # But streamlit execution flow is linear. If we input here, 'current_url' changes here.
    # Checks above might have run with OLD value?
    # Actually, for just DISPLAYING status, it matches.
    pass

if current_url:
    st.sidebar.markdown("**Your Webhook URL:**")
    st.sidebar.code(f"{current_url.rstrip('/')}/webhook", language="text")
    st.sidebar.caption("Copy this to Arkham Alerts")
else:
    st.sidebar.warning("No Webhook URL detected.")
    st.sidebar.caption("Start ngrok to get a public URL")

# Check Local Server
try:
    r_local = requests.get("http://localhost:8000/", timeout=1)
    if r_local.status_code == 200:
        st.sidebar.success("✅ Local Server: Online")
    else:
        st.sidebar.error(f"❌ Local Server: {r_local.status_code}")
except:
    st.sidebar.error("❌ Local Server: Offline")

# Check Tunnel
if current_url:
    try:
        tunnel_base = current_url.replace("/webhook", "")
        r_tunnel = requests.get(tunnel_base, timeout=3)
        # 404/403/200 usually means it reached the server or at least the tunnel endpoint
        if r_tunnel.status_code in [200, 404, 403, 405, 502]: 
                st.sidebar.success("✅ Tunnel: Active")
        else:
                st.sidebar.warning(f"⚠️ Tunnel: {r_tunnel.status_code}")
    except:
        st.sidebar.error("❌ Tunnel: Unreachable")
