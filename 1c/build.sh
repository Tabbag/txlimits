#!/bin/sh
# Создаёт учебную информационную базу 1С «Лимиты клиентов» в 1c/base и настраивает обмен.
# Нужна платформа 1С:Предприятие 8.3 (учебная версия подходит). Путь к 1cv8 можно задать в V8.
#   sh 1c/build.sh
set -e
cd "$(dirname "$0")"
HERE="$(pwd)"
V8="${V8:-/Applications/1cv8t.localized/8.3.27.1688/1cv8t.app/Contents/MacOS/1cv8t}"
BASE="$HERE/base"
BUILD="$HERE/build"
EXCHANGE="$(cd ../exchange && pwd)"

mkdir -p "$BUILD"
if [ ! -f "$BASE/1Cv8.1CD" ]; then
  "$V8" CREATEINFOBASE "File=\"$BASE\"" /Out "$BUILD/create.log"
fi
# пустая конфигурация этой версии платформы - основа для выгрузки
[ -f "$BUILD/empty/Configuration.xml" ] || "$V8" DESIGNER /F "$BASE" /DumpConfigToFiles "$BUILD/empty" /Out "$BUILD/dump.log" /DisableStartupDialogs || true
[ -f "$BUILD/empty/Configuration.xml" ] || { cat "$BUILD/dump.log"; exit 1; }
python3 -I make_config.py "$BUILD/cfg" "$BUILD/empty"
"$V8" DESIGNER /F "$BASE" /LoadConfigFromFiles "$BUILD/cfg" /UpdateDBCfg /Out "$BUILD/load.log" /DisableStartupDialogs
cat "$BUILD/load.log"
"$V8" ENTERPRISE /F "$BASE" /C "НАСТРОИТЬ;$EXCHANGE" /DisableStartupDialogs /DisableStartupMessages
"$V8" ENTERPRISE /F "$BASE" /C "ЗАПОЛНИТЬ" /DisableStartupDialogs /DisableStartupMessages
echo "база: $BASE"
echo "каталог обмена: $EXCHANGE"
