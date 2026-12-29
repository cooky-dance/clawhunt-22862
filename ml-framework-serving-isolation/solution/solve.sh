#!/bin/sh
# Reference solution: put the fixed package and its tests over /app.
set -eu
source_dir="$(dirname "$0")/files"
rm -rf /app/servelane
cp -r "$source_dir/." /app/
