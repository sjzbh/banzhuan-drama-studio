@echo off
cd /d "%~dp0"
title Banzhuan Drama Studio
python server.py %*
if errorlevel 1 pause
