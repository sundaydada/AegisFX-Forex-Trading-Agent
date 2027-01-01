@echo off
rem Double click this file to start AegisFX. See docs\council_engine.md.
title AegisFX
cd /d "%~dp0"
python council.py app
if errorlevel 1 pause
