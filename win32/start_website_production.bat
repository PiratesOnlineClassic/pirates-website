@echo off 
title Pirates Online Website (Production)
cd ../

:main
python3 application.py --config=config/config_production.json
pause
goto :main