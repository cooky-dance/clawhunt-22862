#!/bin/bash
# Harbor verifier: reward is 1 only if the whole suite passes.
mkdir -p /logs/verifier
echo 0 > /logs/verifier/reward.txt
cd /tests || exit 0
if env -u PYTHONPATH timeout -k 10 600 python -m pytest -q -p no:cacheprovider --tb=short \
    -c /dev/null --rootdir /tests --ignore=/tests/baseline /tests; then
    echo 1 > /logs/verifier/reward.txt
fi
exit 0
