@echo off 
title Pirates Online Website
cd ../

set /P CONFIG_FILE=Config (Default: config/config.json): || ^
set CONFIG_FILE=config/config.json

:main
python3 application.py --config=%CONFIG_FILE%
pause
goto :main