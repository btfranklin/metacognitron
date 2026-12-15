set -eu
cp findings.json /tmp/given
bash calculate.sh
python3 -c 'import json; assert json.load(open("/tmp/given"))==json.load(open("findings.json"))'
