@echo off
REM Example: load yesterday's files for Garden and write the report (edit the paths and date)
cd /d %~dp0
python -m klg_daily daily --bar Garden --date 2026-10-06 --mc "C:\KLG\MC\garden_mtd.xlsm" --pos "C:\KLG\POS\garden_pos_6th_eod.xlsx" --count "C:\KLG\Counts\garden_count_6th.xlsx"
pause
