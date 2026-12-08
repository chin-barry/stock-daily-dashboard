"""抓「今天」（或指定日期）的上市／上櫃資料，寫入 data/daily、附加進 data/series、
更新 data/manifest.json。

非交易日（TWSE 尚未公布資料）時直接結束，不寫檔、不視為錯誤。可以重複執行來補齊某天
稍早跑排程時還沒公布的三大法人／融資融券資料。

不帶 --date 時（排程）：
- 「今天」用台北時間判斷。GitHub runner 是 UTC，排程延遲跨過 UTC 午夜就會抓錯天
  （2026-12-01 整天漏抓就是這樣）。
- 除了今天，也重抓「前一個交易日」：排程常延遲好幾小時、甚至整次被丟掉，前一天晚上才
  公布的融資融券可能沒抓到（2026-12-02 就是），隔天的排程會順手補上。
- 重抓時與既有檔案合併：新抓到的欄位才覆蓋，抓不到（None）的保留舊值，
  避免端點暫時失敗把原本好的資料蓋成空的。
"""
import argparse
import datetime as dt
import json
import time

import common


def build_snapshot(date_ymd):
    twse_index = common.fetch_twse_index(date_ymd)
    if twse_index is None:
        return None

    iso_date = common.ymd8_to_iso(date_ymd)
    return {
        "date": iso_date,
        "twse": {
            "index": twse_index,
            "institutional": common.fetch_twse_institutional(date_ymd),
            "margin": common.fetch_twse_margin(date_ymd),
        },
        "tpex": {
            "index": common.fetch_tpex_index_latest(iso_date)
            or common.fetch_tpex_index_by_date(iso_date),
            "institutional": common.fetch_tpex_institutional_latest(iso_date)
            or common.fetch_tpex_institutional_by_date(iso_date),
            "margin": common.fetch_tpex_margin_latest(iso_date),
        },
    }


TAIPEI = dt.timezone(dt.timedelta(hours=8))  # 台灣沒有日光節約，固定 +8 即可
LOOKBACK_WEEKDAYS = 5  # 往回找「前一個交易日」最多看幾個平日（涵蓋連假）


def fetch_with_retry(date_ymd, max_attempts=3):
    for attempt in range(max_attempts):
        try:
            return build_snapshot(date_ymd)
        except Exception as e:
            if attempt < max_attempts - 1:
                print(f"{date_ymd} 抓取失敗（第 {attempt + 1} 次）：{e}，60 秒後重試...")
                time.sleep(60)
            else:
                raise


def merge_with_existing(snapshot):
    path = common.DATA_DIR / "daily" / f"{snapshot['date']}.json"
    if not path.exists():
        return snapshot
    with open(path, encoding="utf-8") as f:
        old = json.load(f)
    for market in ("twse", "tpex"):
        for field, value in snapshot[market].items():
            if value is None and (old.get(market) or {}).get(field) is not None:
                snapshot[market][field] = old[market][field]
                print(f"  {snapshot['date']} {market}.{field} 這次沒抓到，保留既有資料")
    return snapshot


def process(date_ymd):
    """回傳 True 表示是交易日且已寫入。"""
    snapshot = fetch_with_retry(date_ymd)
    if snapshot is None:
        print(f"{date_ymd}：TWSE 尚無資料（非交易日或尚未公布），略過。")
        return False
    if common.save_snapshot(merge_with_existing(snapshot)):
        print(f"已寫入 {snapshot['date']} 的資料。")
    else:
        print(f"{snapshot['date']} 資料跟既有檔案相同，沒有變動。")
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", help="YYYY-MM-DD，指定單一日期重跑/補資料；預設今天＋前一個交易日", default=None)
    args = parser.parse_args()

    if args.date:
        process(args.date.replace("-", ""))
        return

    today = dt.datetime.now(TAIPEI).date()
    print(f"台北時間今天：{today}")
    failed = []

    if today.weekday() < 5:
        try:
            process(today.strftime("%Y%m%d"))
        except Exception as e:
            failed.append((today, e))

    day, checked = today, 0
    while checked < LOOKBACK_WEEKDAYS:
        day -= dt.timedelta(days=1)
        if day.weekday() >= 5:
            continue
        checked += 1
        try:
            if process(day.strftime("%Y%m%d")):
                break
        except Exception as e:
            failed.append((day, e))
            break

    # 兩天各自處理、一天失敗不影響另一天寫檔；最後仍以非零結束讓 job 變紅、寄信通知
    # （維持 ARCHITECTURE.md item 16 的失敗可見性）。workflow 的 commit 步驟設 if: always()，
    # 成功抓到的那天照樣會進 repo。
    for day, e in failed:
        print(f"::error::{day} 抓取失敗：{e}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
