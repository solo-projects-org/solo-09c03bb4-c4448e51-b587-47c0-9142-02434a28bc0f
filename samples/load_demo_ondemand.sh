#!/usr/bin/env bash
# 演示“首页按题库题号按需取数”与“新增只覆盖少数题的卷型 C”：
#   1) 载入既有 A/B 卷样例（5 笔成功发布）；
#   2) 上传只覆盖题库第 1、2 题的新卷型 C 对照表（发布 v6，C 列对其余题应为 0）；
#   3) site03 按 C 卷第 1、2 题报送（发布 v7）；
#   4) 调用按需查题 API：查第 3 题应看到 C_count 全 0 的列；查第 1 题应看到 C 的人数。
# 用法：samples/load_demo_ondemand.sh [BASE_URL]   默认 http://localhost:5000
set -euo pipefail
BASE="${1:-http://localhost:5000}"
cd "$(dirname "$0")"

echo "== 1. 载入 A/B 卷基础样例 =="
./load_samples.sh "$BASE"

echo
echo "== 2. 上传新增卷型 C 的对照表（只覆盖题库第 1、2 题） =="
curl -sf -F paper_type=C -F file=@mapping_C_partial.csv "$BASE/api/mappings" | python3 -m json.tool

echo
echo "== 3. 考点 site03 仅按 C 卷第 1、2 题报送 =="
curl -sf -F site=site03 -F paper_type=C -F file=@report_site03_C.csv "$BASE/api/reports" | python3 -m json.tool

echo
echo "== 4a. 按需查题库第 3 题（C 未覆盖 -> 每个选项都应有 C_count=0 列） =="
curl -s "$BASE/api/questions/3" | python3 -m json.tool

echo
echo "== 4b. 按需查题库第 1 题（C 有报送：A/B/C/D = 101/102/103/104） =="
curl -s "$BASE/api/questions/1" | python3 -m json.tool

echo
echo "== 4c. 锁定 v6（C 对照表刚发布、C 尚无报送）查第 3 题，并核对下载链接 =="
curl -s "$BASE/api/questions/3?version=6" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print("version_id =", d["version_id"], "| latest =", d["latest_version_id"])
print("paper_types =", d["paper_types"])
print("columns =", d["columns"])
for row in d["rows"]:
    print(row)
print("download_url =", d["download_url"])
'

echo
echo "演示完成：打开 $BASE/ ，在“按题库题号按需查询”输入 3 或 1 并回车即可看到上述结果。"
