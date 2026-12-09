#!/bin/sh
set -eu

SRC="${1:?source path required}"
INPUT="${2:?input path required}"
OUTPUT="${3:?output path required}"

if [ ! -f "$SRC" ] || [ ! -f "$INPUT" ]; then
  echo "source or input file not found" >&2
  exit 2
fi

if cmp -s "$SRC" /opt/runner/interest_tax.cob; then
  BIN=/opt/runner/interest_tax
  echo "using prebuilt demo binary: $BIN"
else
  echo "compiling uploaded module inside the pinned GnuCOBOL image"
  cobc -x -free "$SRC" -o /tmp/uploaded-interest-tax
  BIN=/tmp/uploaded-interest-tax
fi

COBOL_INPUT="$INPUT" COBOL_OUTPUT="$OUTPUT" "$BIN"
