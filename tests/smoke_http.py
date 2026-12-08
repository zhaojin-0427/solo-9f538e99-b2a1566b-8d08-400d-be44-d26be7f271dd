"""端到端 HTTP 冒烟脚本（不用 pytest，纯 urllib 驱动真实服务）。

流程：载入示范树 → 剪口最少出单 → 一口报剪不了触发重排 →
旧单回报被退 → 逐口剪完新单 → 核对完工 → 再出 min_loss 单对比。
"""
import re
import sys
import urllib.request
import urllib.parse
import http.cookiejar

BASE = "http://127.0.0.1:5000"
class RedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # urllib 默认对 302 POST 会改 GET，正好符合 PRG 模式；保持自动跟随。
        return super().redirect_request(req, fp, code, msg, headers, newurl)


cj = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(cj), RedirectHandler()
)


def post(path, data=None):
    body = urllib.parse.urlencode(data or {}).encode()
    req = urllib.request.Request(BASE + path, data=body)
    resp = opener.open(req)
    return resp.status, resp.geturl(), resp.read().decode()


def get(path):
    resp = opener.open(BASE + path)
    return resp.status, resp.read().decode()


def cut_ids(html):
    return list(dict.fromkeys(re.findall(r"/cuts/(\d+)/report", html)))


def strong_codes(html):
    return re.findall(r"<strong>([A-Za-z0-9]+)</strong>", html)


failures = []

def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, detail)
    if not cond:
        failures.append(name)

# 1. 载入示范树
_, url, _ = post("/demo")
tid = url.rstrip("/").split("/")[-1]
_, tree_html = get(f"/trees/{tid}")
check("示范树页面含必留梢", "必留" in tree_html)

# 2. min_cuts 出单
_, url, _ = post(f"/trees/{tid}/plan", {"principle": "min_cuts"})
o1 = url.rstrip("/").split("/")[-1]
_, html1 = get(f"/orders/{o1}")
check("首单4个剪口", "剪口数量</th><td>4" in html1)
check("首单损失1个健梢", "预计一并剪去普通健梢</th><td>1" in html1)
check("首单剪口=A,B1,B2,B3", strong_codes(html1) == ["A", "B1", "B2", "B3"], str(strong_codes(html1)))

# 3. 第一口(A)报剪不了 → 自动重排
ids1 = cut_ids(html1)
_, url, _ = post(f"/cuts/{ids1[0]}/report", {"result": "blocked"})
o2 = url.rstrip("/").split("/")[-1]
check("重排产生新单", o2 != o1)
_, html2 = get(f"/orders/{o2}")
check("新单标注由旧单重排而来", "重排而来" in html2)
check("新单剪口=A1,A2,B1,B2,B3",
      strong_codes(html2) == ["A1", "A2", "B1", "B2", "B3"], str(strong_codes(html2)))
check("新单0健梢损失", "预计一并剪去普通健梢</th><td>0" in html2)

# 4. 旧单剪口再回报 → 被拒（旧单回报退回）；跟随重定向后 flash 在目标页
status, url, body = post(f"/cuts/{ids1[0]}/report", {"result": "done"})
check("旧单回报被退回", "旧单回报已退回" in body)

# 5. 新单逐口报剪完；最后一口跟随 302，flash 与完工状态落在工单页
ids2 = cut_ids(html2)
for cid in ids2[:-1]:
    post(f"/cuts/{cid}/report", {"result": "done"})
_, last_url, last_body = post(f"/cuts/{ids2[-1]}/report", {"result": "done"})
check("最后一口回报后回到工单页", f"/orders/{o2}" in last_url)
check("页面提示核对通过", "核对通过" in last_body)
_, html_done = get(f"/orders/{o2}")
check("全部剪完工单completed", "status-completed\">completed" in html_done)

# 6. 完工后再出单 → 空方案
_, url, _ = post(f"/trees/{tid}/plan", {"principle": "min_cuts"})
o3 = url.rstrip("/").split("/")[-1]
_, html3 = get(f"/orders/{o3}")
check("完工后出空单0剪口", "剪口数量</th><td>0" in html3)

# 7. 历史工单：首单 blocked、第二单 completed
_, hist = get(f"/trees/{tid}")
check("历史含blocked单", "status-blocked\">blocked" in hist)
check("历史含completed单", "status-completed\">completed" in hist)

print()
if failures:
    print("SMOKE FAILURES:", failures)
    sys.exit(1)
print("ALL SMOKE CHECKS PASSED")
