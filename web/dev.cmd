@echo off
rem score2video web on Windows: double-click, or run "dev.cmd smoke ..." from cmd/PowerShell.
rem It runs dev.sh with Git Bash in this window and keeps the window open at the end, so the
rem message (or the error) can be read.
setlocal
chcp 65001 >nul
set "GITBASH="
for %%p in ("%ProgramFiles%\Git\bin\bash.exe" "%ProgramFiles(x86)%\Git\bin\bash.exe" "%LocalAppData%\Programs\Git\bin\bash.exe") do (
  if not defined GITBASH if exist "%%~p" set "GITBASH=%%~p"
)
if not defined GITBASH (
  echo Nao achei o Git Bash. Instale o Git for Windows: https://git-scm.com/download/win
  pause
  exit /b 1
)
"%GITBASH%" "%~dp0dev.sh" %*
set "CODE=%ERRORLEVEL%"
echo.
if not "%CODE%"=="0" echo Parou com erro (codigo %CODE%): leia a mensagem acima.
pause
exit /b %CODE%
