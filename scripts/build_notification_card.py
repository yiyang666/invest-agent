"""Render local notification evidence as a read-only Feishu Card 2.0 payload."""
from __future__ import annotations

import argparse
import json
from decimal import Decimal
from pathlib import Path


def block(text: str, color: str) -> dict:
    return {"tag": "column_set", "flex_mode": "none", "columns": [
        {"tag": "column", "width": "weighted", "weight": 1,
         "background_style": color + "-50", "padding": "12px",
         "elements": [{"tag": "markdown", "content": text}]}]}


def build_card(title: str, subtitle: str, summary: str, detail: str,
               kind: str = "normal") -> dict:
    color = {"portfolio": "blue", "normal": "green", "action": "orange", "error": "red"}[kind]
    return {
        "schema": "2.0",
        "config": {"width_mode": "default", "enable_forward": False,
                   "summary": {"content": title + " · " + summary[:80]}},
        "header": {"title": {"tag": "plain_text", "content": title},
                   "subtitle": {"tag": "plain_text", "content": subtitle},
                   "template": color,
                   "icon": {"tag": "standard_icon", "token": "notice_colorful"}},
        "body": {"direction": "vertical", "padding": "12px", "vertical_spacing": "12px",
                 "elements": [block("**" + summary + "**", color),
                              block(detail, "grey"),
                              {"tag": "markdown", "text_size": "notation",
                               "content": "<font color='grey'>仅供人工判断 · 未生成订单 · 未发生交易</font>"}]},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True,
                        help="JSON with title, subtitle, summary, detail and kind")
    args = parser.parse_args()
    payload = json.loads(args.input.read_text())
    print(json.dumps(build_card(**payload), ensure_ascii=False))


def build_portfolio_card(snapshot: dict, subtitle: str | None = None) -> dict:
    """Keep dates and missing values explicit; calculate weights with Decimal."""
    money = lambda value: format(Decimal(str(value)), ',.2f')
    total = Decimal(snapshot['total_assets'])
    positions = snapshot['positions']
    available = [p for p in positions if p.get('latest_income') is not None]
    latest_total = sum((Decimal(str(p['latest_income'])) for p in available), Decimal(0))
    dates = {p.get('income_date') for p in available}
    if not available:
        income_summary = '最新日收益 待更新'
    elif len(available) == len(positions) and len(dates) == 1 and None not in dates and '' not in dates:
        income_summary = '最新日收益 ¥' + money(latest_total) + '（' + next(iter(dates)) + '）'
    else:
        income_summary = '最新日收益已报部分合计 ¥' + money(latest_total)
        income_summary += '（日期未统一/待核验，非当日收益合计；覆盖' + str(len(available)) + '/' + str(len(positions)) + '只）'
    rows = []
    for position in positions:
        weight = Decimal(position['market_value']) / total * 100 if total else Decimal(0)
        rows.append({
            'fund': str(position.get('fund_name') or '') + '\n' + position['fund_code'],
            'value': money(position['market_value']),
            'weight': format(weight, '.2f') + '%',
            'holding': money(position['holding_income']) if position.get('holding_income') is not None else '待更新',
            'daily': money(position['latest_income']) if position.get('latest_income') is not None else '待更新',
            'date': position.get('income_date') or '待更新',
            'status': '待确认' if position.get('status') == 'pending_confirmation' else '已确认',
        })
    card = build_card('持仓与收益日报', subtitle or snapshot['as_of'],
                      '总资产 ¥' + money(total) + '\n' + income_summary,
                      '基金 ¥' + money(snapshot['total_fund_value']) + ' · 现金 ¥' + money(snapshot['cash'])
                      + '\n最新日收益按各自日期展示；日期缺失不代表今日收益。', 'portfolio')
    table = {'tag': 'table', 'page_size': 10, 'row_height': 'middle',
             'freeze_first_column': True,
             'header_style': {'bold': True, 'background_style': 'grey', 'lines': 1},
             'columns': [{'name': key, 'display_name': label, 'data_type': 'text',
                          'width': '200px' if key == 'fund' else '100px'}
                         for key, label in [('fund', '基金 / 代码'), ('value', '市值（元）'),
                                            ('weight', '资产占比'), ('holding', '持有收益'),
                                            ('daily', '最新日收益'), ('date', '收益日期'), ('status', '状态')]],
             'rows': rows}
    card['body']['elements'].insert(2, table)
    return card


if __name__ == "__main__":
    main()
