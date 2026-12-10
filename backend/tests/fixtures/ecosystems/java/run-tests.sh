#!/bin/sh
set -eu
build_dir="${TMPDIR:-/tmp}/verifix-java-repro"
rm -rf "$build_dir"
mkdir -p "$build_dir"
javac -d "$build_dir" src/Orders.java tests/ReproTest.java
java -cp "$build_dir" ReproTest
