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
# Database setup
DB_FILE = "inflows.db"
# --- DATA LOADING & PROCESSING ---
def load_and_process_data(start_dt, end_dt, resample_freq='1min'):
    conn = sqlite3.connect(DB_FILE)
    query = "SELECT * FROM inflows"
    df = pd.read_sql_query(query, conn)
    conn.close()
    
    if df.empty:
        return pd.DataFrame(), pd.DataFrame()
    df['timestamp'] = pd.to_datetime(df['timestamp'], format='mixed', utc=True).dt.tz_localize(None)
    
    mask = (df['timestamp'] >= start_dt) & (df['timestamp'] <= end_dt)
    df = df.loc[mask].copy()
    if df.empty:
        return pd.DataFrame(), pd.DataFrame()
    # 1. RESAMPLE TO CANDLES
    df_hourly = df.set_index('timestamp').groupby([pd.Grouper(freq=resample_freq), 'currency'])['amount_usd'].sum().unstack(fill_value=0)
    
    if 'BTC' not in df_hourly.columns: df_hourly['BTC'] = 0.0
    if 'USDT' not in df_hourly.columns: df_hourly['USDT'] = 0.0
    # 2. CALCULATE NET FLOW DELTA
    df_hourly['total_volume'] = df_hourly['BTC'] + df_hourly['USDT']
    df_hourly['net_flow_delta'] = df_hourly['USDT'] - df_hourly['BTC']
    return df, df_hourly
def fetch_btc_price_analysis(start_dt, end_dt, interval='1m'):
    try:
        exchange = ccxt.binance({'enableRateLimit': True})
        since = int(start_dt.timestamp() * 1000)
        step_ms = 60000 if interval == '1m' else 300000
        
        all_ohlcv = []
        current_since = since
        
        while True:
            ohlcv = exchange.fetch_ohlcv('BTC/USDT', interval, since=current_since, limit=1000)
            if not ohlcv:
                break
            
            all_ohlcv.extend(ohlcv)
            
            last_timestamp = ohlcv[-1][0]
            if last_timestamp >= int(end_dt.timestamp() * 1000) or len(ohlcv) < 1000:
                break
                
            current_since = last_timestamp + step_ms
            
        if not all_ohlcv:
            return pd.DataFrame()
        columns = ['timestamp', 'Open', 'High', 'Low', 'Close', 'Volume']
        price_df = pd.DataFrame(all_ohlcv, columns=columns)
        
        price_df['timestamp'] = pd.to_datetime(price_df['timestamp'], unit='ms')
        price_df.set_index('timestamp', inplace=True)
        
        price_df = price_df[price_df.index <= end_dt]
        if price_df.empty:
            return pd.DataFrame()
        price_df['pct_change'] = price_df['Close'].pct_change() * 100
        return price_df
        
    except Exception as e:
        print(f"Error fetching data from Binance: {e}")
        return pd.DataFrame()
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
st.set_page_config(page_title="Crypto Flow Analyzer", layout="wide", page_icon="📊")
st.markdown("""
> **Hypothesis**: Significant BTC inflows (dominating USDT) indicate potential selling pressure, while USDT inflows indicate buying power.
""")
st.sidebar.header("Configuration")
st.sidebar.markdown("**[Config] Webhook Configuration**")
ngrok_url = get_ngrok_url()
if ngrok_url:
    st.sidebar.success("[OK] Ngrok Detected")
    current_url = ngrok_url
else:
    st.sidebar.info("[Info] Tunnel detection skipped (Using Localtunnel/Cloudflare?)")
    current_url = st.sidebar.text_input("Enter Tunnel URL (for reference):", value="https://crypto.loca.lt")
if current_url:
    st.sidebar.markdown("**Your Webhook URL:**")
    st.sidebar.code(f"{current_url.rstrip('/')}/webhook", language="text")
    st.sidebar.caption("Copy this to Arkham Alerts")
timeframe_label = st.sidebar.selectbox("Timeframe", ["1 Minute", "5 Minutes"], index=1)
if timeframe_label == "1 Minute":
    resample_freq = "1min"; api_interval = "1m"; tf_short = "1m"
else:
    resample_freq = "5min"; api_interval = "5m"; tf_short = "5m"
st.title(f"BTC / USDT inFlow Dominance vs Price Action ({timeframe_label})")
refresh_enabled = st.sidebar.checkbox("Enable Live Updates (60s)", value=True)
if refresh_enabled:
    count = st_autorefresh(interval=60 * 1000, key="datarefresh")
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
        price_df = fetch_btc_price_analysis(start_dt, end_dt, interval=api_interval)
    if price_df.empty:
        st.warning("Insufficient Price Data from Binance. Please check your internet connection or date range.")
    else:
        price_df.index = price_df.index.tz_localize(None) 
        
        if hourly_df.empty:
            hourly_df = pd.DataFrame(columns=['BTC', 'USDT']) 
        
        combined_df = price_df[['Close', 'pct_change']].join(hourly_df, how='left')
        combined_df['BTC'] = combined_df['BTC'].fillna(0)
        combined_df['USDT'] = combined_df['USDT'].fillna(0)
        combined_df['net_flow_delta'] = combined_df['USDT'] - combined_df['BTC']
        combined_df['rolling_btc'] = combined_df['BTC'].rolling('1h').sum()
        combined_df['rolling_usdt'] = combined_df['USDT'].rolling('1h').sum()
        
        combined_df['next_hour_return'] = combined_df['pct_change'].shift(-1)
        valid_corr_df = combined_df.dropna()
        
        if not raw_df.empty:
            usdt_count = len(raw_df[raw_df['currency'] == 'USDT'])
            btc_count = len(raw_df[raw_df['currency'] == 'BTC'])
        else:
            usdt_count = 0; btc_count = 0
        has_correlation_data = not hourly_df.empty and len(valid_corr_df) > 5
        
        if has_correlation_data:
            corr_coef = valid_corr_df['net_flow_delta'].corr(valid_corr_df['next_hour_return'])
            if corr_coef > 0.3: corr_text = "Positive (Supporting Hypothesis)"
            elif corr_coef < -0.3: corr_text = "Negative (Contradicting)"
            else: corr_text = "Neutral / No Correlation"
            corr_display = f"{corr_coef:.2f}"; corr_help = corr_text
        else:
            corr_display = "N/A"; corr_help = "Not enough data points (>5) for correlation."
        c1, c2, c3, c4 = st.columns(4)
        usdt_sum = hourly_df['USDT'].sum() if not hourly_df.empty else 0
        btc_sum = hourly_df['BTC'].sum() if not hourly_df.empty else 0
        
        c1.metric("Net USDT Inflow", f"${usdt_sum:,.0f}", f"{usdt_count} Events")
        c2.metric("Net BTC Inflow", f"${btc_sum:,.0f}", f"{btc_count} Events", delta_color="inverse")
        c3.metric("Predictive Correlation (r)", corr_display, delta=None, help=corr_help)
        last_price = price_df['Close'].iloc[-1]
        c4.metric("Current BTC Price", f"${last_price:,.2f}")
        
        fig = make_subplots(
            rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.03, row_heights=[0.6, 0.4],
            specs=[[{"secondary_y": False}], [{"secondary_y": False}]]
        )
        fig.add_trace(go.Scatter(
            x=combined_df.index, y=combined_df['rolling_usdt'], name="USDT Inflow (1H Rolling)", mode='lines',
            line=dict(color='#00CC96', width=2), fill='tozeroy', fillcolor='rgba(0, 204, 150, 0.1)',
            hovertemplate="<b>USDT 1H Rolling</b><br>Time: %{x}<br>Total: $%{y:,.0f}<extra></extra>", legendgroup="Inflows"
        ), row=1, col=1)
        fig.add_trace(go.Scatter(
            x=combined_df.index, y=combined_df['rolling_btc'], name="BTC Inflow (1H Rolling)", mode='lines',
            line=dict(color='#EF553B', width=2), fill='tozeroy', fillcolor='rgba(239, 85, 59, 0.1)',
            hovertemplate="<b>BTC 1H Rolling</b><br>Time: %{x}<br>Total: $%{y:,.0f}<extra></extra>", legendgroup="Inflows"
        ), row=1, col=1)
        fig.add_trace(go.Scatter(
            x=combined_df.index, y=combined_df['Close'], name="BTC Price ($)",
            line=dict(color='orange', width=2), legendgroup="Price"
        ), row=2, col=1)
        std_dev = combined_df['net_flow_delta'].std()
        anomalies = combined_df[abs(combined_df['net_flow_delta']) > (2 * std_dev)]
        if not anomalies.empty:
            fig.add_trace(go.Scatter(
                x=anomalies.index, y=anomalies['Close'], mode='markers', name='High Delta Anomaly',
                marker=dict(color='yellow', size=8, symbol='star'),
                text=anomalies['net_flow_delta'].apply(lambda x: f"Net Delta: ${x:,.0f}"), legendgroup="Signals"
            ), row=2, col=1)
        if not combined_df.empty:
            last_idx = combined_df.index.max()
            max_t = last_idx + timedelta(minutes=10)
            last_price_val = combined_df['Close'].iloc[-1]
            fig.add_annotation(
                x=last_idx, y=last_price_val, xref="x2", yref="y2", text=f"{last_price_val:,.2f}",
                showarrow=True, arrowhead=0, ax=0, ay=-25,
                bgcolor="#EF553B" if combined_df['pct_change'].iloc[-1] < 0 else "#00CC96",
                font=dict(color="white", size=12, family="monospace"), bordercolor="#2A2E39", borderwidth=1
            )
        else:
            max_t = datetime.utcnow() + timedelta(minutes=10)
        
        min_t = max_t - timedelta(hours=6)
        grid_interval_ms = 300000 if timeframe_label == "5 Minutes" else 60000
        
        fig.update_layout(
            title_text=f"Inflow Dominance (1H Rolling) vs BTC Price",
            hovermode="x unified", height=700, template="plotly_dark",
            legend=dict(orientation="h", y=1.02), paper_bgcolor="#131722", plot_bgcolor="#131722",
            xaxis2=dict(gridcolor="#2A2E39", range=[min_t, max_t], title="Time", showgrid=True, tickmode='linear', dtick=grid_interval_ms),
            xaxis=dict(gridcolor="#2A2E39", range=[min_t, max_t], showspikes=True, spikemode='across', showgrid=True, tickmode='linear', dtick=grid_interval_ms),
            yaxis=dict(gridcolor="#2A2E39", title="1H Rolling Volume ($)"), yaxis2=dict(gridcolor="#2A2E39", title="Price ($)")
        )
        st.plotly_chart(fig, width="stretch")
    st.markdown("### Recent Webhook Logs")
    
    try:
        conn = sqlite3.connect(DB_FILE)
        logs_df = pd.read_sql_query("SELECT timestamp, currency, amount_usd, destination, raw_data FROM inflows ORDER BY timestamp DESC LIMIT 1000", conn)
        conn.close()
        
        if not logs_df.empty:
            usdt_df = logs_df[logs_df['currency'] == 'USDT']
            btc_df = logs_df[logs_df['currency'] == 'BTC']
            st.markdown("---")
            col_usdt, col_btc = st.columns(2)
            
            with col_usdt:
                st.subheader(":green[USDT Inflows]")
                if not usdt_df.empty:
                     for index, row in usdt_df.iloc[:20].iterrows():
                        ts_str = pd.to_datetime(row['timestamp']).strftime('%H:%M:%S')
                        summary = f"{ts_str} | ${row['amount_usd']:,.0f} | -> {row['destination']}"
                        with st.expander(f":green[(USDT)] {summary}"):
                             st.code(row['raw_data'], language='text')
                else: st.info("No USDT Inflows yet.")
            with col_btc:
                st.subheader(":red[BTC Inflows]")
                if not btc_df.empty:
                     for index, row in btc_df.iloc[:20].iterrows():
                        ts_str = pd.to_datetime(row['timestamp']).strftime('%H:%M:%S')
                        summary = f"{ts_str} | ${row['amount_usd']:,.0f} | -> {row['destination']}"
                        with st.expander(f":red[(BTC)] {summary}"):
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
                    st.code(row['raw_data'], language='text')
        else:
            st.info("No skipped alerts recorded.")
    except Exception as e:
        if "no such table" in str(e): st.info("Initializing...")
        else: st.error(f"Error loading skipped logs: {e}")
    with st.expander("Detailed Data View"):
        st.dataframe(combined_df.style.format({'BTC': '${:,.0f}', 'USDT': '${:,.0f}', 'Close': '${:,.2f}'}))
else:
    st.info("Select a date range to begin.")
