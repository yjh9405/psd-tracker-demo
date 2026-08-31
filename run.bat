@echo off
cd /d "%~dp0"
if not exist "data\psd_log.csv" (
    py -m pip install -r requirements.txt
    py make_demo_data.py
)
py -m streamlit run app.py
