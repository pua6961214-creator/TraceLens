$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
if(Test-Path 'C:\Program Files\Java\jdk-21\bin\javac.exe'){$env:JAVA_HOME='C:\Program Files\Java\jdk-21'}
$mvn='../tools/apache-maven-3.9.11/bin/mvn.cmd'
if(!(Test-Path $mvn)){$mvn='mvn.cmd'}
& $mvn -B -ntp package
if($LASTEXITCODE -ne 0){throw 'Build failed'}
