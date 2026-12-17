#!/usr/bin/env bash
cd "$(dirname "$0")/.." || exit 1
exec ./vendor/bin/Linux/premake/premake5 --os=linux gmake2
