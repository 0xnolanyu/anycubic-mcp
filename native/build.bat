@echo off
rem Build kx_cam.exe (Agora RTC camera frame puller) with MSVC.
rem
rem Usage:  build.bat <Agora SDK "sdk" folder> [output folder]
rem   The first argument is the "sdk" folder of the Agora Native SDK for
rem   Windows, the one that contains high_level_api, low_level_api and x86_64.
rem   The optional second argument is where kx_cam.exe is written
rem   (default: the folder of this script).
rem
rem   The script calls vcvars64.bat itself, so it runs from any command
rem   prompt. If Visual Studio 2022 Community is not installed at the default
rem   location, point VCVARS at your vcvars64.bat first.
rem
rem Example:  build.bat C:\sdk\Agora_Native_SDK_for_Windows_FULL\sdk
setlocal
if "%~1"=="" (
  echo usage: build.bat ^<agora sdk folder^> [output folder]
  echo example: build.bat C:\sdk\Agora_Native_SDK_for_Windows_FULL\sdk
  exit /b 2
)
set "SDK=%~1"
set "OUT=%~2"
if "%OUT%"=="" set "OUT=%~dp0"
if not exist "%SDK%\high_level_api\include" (
  echo error: "%SDK%\high_level_api\include" not found - pass the SDK "sdk" folder
  exit /b 2
)
if not exist "%SDK%\x86_64" (
  echo error: "%SDK%\x86_64" not found - the FULL SDK package is required
  exit /b 2
)
if "%VCVARS%"=="" set "VCVARS=%ProgramFiles%\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat"
if not exist "%VCVARS%" (
  echo error: vcvars64.bat not found at "%VCVARS%" - run from a Native Tools Command Prompt with VCVARS set to its path
  exit /b 2
)
call "%VCVARS%" >nul 2>&1
if not exist "%OUT%" mkdir "%OUT%"
pushd "%OUT%"
cl /nologo /EHsc /std:c++17 /W3 /MD /I"%SDK%\high_level_api\include" /I"%SDK%\low_level_api\include" "%~dp0kx_cam.cpp" /Fe:kx_cam.exe /link /LIBPATH:"%SDK%\x86_64" agora_rtc_sdk.dll.lib gdiplus.lib user32.lib
set "RC=%ERRORLEVEL%"
popd
echo EXITCODE=%RC%
exit /b %RC%
