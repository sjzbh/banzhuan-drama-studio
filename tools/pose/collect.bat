@echo off
rem 漫剧姿势资源包 · 无人值守采集
rem 由 Windows 计划任务调用，不需要任何会话。
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PY=C:\Users\30244\AppData\Local\Programs\Python\Python310\python.exe
set TOOL=G:\harness\prompt-darkroom\tools\pose
set LOG=G:\harness\prompt-darkroom\tools\pose\collect.log

cd /d "%TOOL%"
echo. >> "%LOG%"
echo ================ %date% %time% ================ >> "%LOG%"
"%PY%" collect_poses.py --max-bv 3 --seconds 900 >> "%LOG%" 2>&1
echo exit=%errorlevel% >> "%LOG%"
