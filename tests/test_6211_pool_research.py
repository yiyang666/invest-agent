from datetime import date,timedelta
from decimal import Decimal
from types import SimpleNamespace
import unittest

from invest_agent.backtest.cashflow_6211_research import Ledger, Lot, direction
from scripts.collect_eastmoney_cash_distributions import parse_html

D=Decimal


class FakeInputs:
    def __init__(self):
        self.calendar=[date(2025,1,2)+timedelta(days=i) for i in range(28)]
        self.plans=[]
        self.routes={c:{"fund_code":c,"group_id":"robotics","risk_cluster":"technology_hardware"}
                     for c in ("020894","014881")}
        self.distributions=[]
        rule={"discounted_first_tier_purchase_fee_rate":0,"redemption_fee_tiers":[
            {"label":"30天以上(包含)","rate_display":"0%"}]}
        self.fees={c:rule for c in [*self.routes,"006932","000216"]}
    def mark(self,code,when):
        return SimpleNamespace(nav=D(1),nav_date=when)
    def exact(self,code,when):return D(1)
    def shift(self,when,sessions):return when+timedelta(days=sessions)
    def lag(self,code,kind,extra=0):return (7 if kind=="redemption_arrival" else 1)+extra
    def erp(self,when):return None
    def stats(self,code,when,extra=0):
        if code not in self.routes:return None
        return dict(count=201,vol=.3,ret=0,min_rsi=30,drawdown=.2,rebound=.05,
                    rsi=40,cur=1,ma5=1,ma10=1,ma20=1,pullback=0)


class PoolResearchTests(unittest.TestCase):
    def test_revolving_buffer_buys_before_bond_arrival_without_duplicate_funding(self):
        inp=FakeInputs()
        inp.spec={'execution_assumptions':{'wallet_buffer_mode':'revolving_cash_bridge'}}
        when=date(2025,1,10)
        ledger=Ledger(inp,when,date(2025,1,20),initial_buffer_cny=2000,wallet_buffer_target_cny=2000)
        ledger.lots=[Lot('006932',date(2024,1,1),date(2024,1,2),D(3000),D(1))]
        self.assertEqual(ledger.satellite_cash(when),D(2000))
        self.assertTrue(ledger.submit_buy('020894',D(1000),when,'satellite_entry'))
        self.assertEqual(ledger.cash,D(1000))
        self.assertEqual(ledger.replenish_buffer(when),D(1000))
        self.assertEqual(ledger.replenish_buffer(when),0)
        ledger.price_orders(when)
        self.assertEqual(ledger.cash,D(1000))
        self.assertEqual(ledger.replenish_buffer(when),0)
        ledger.settle(when+timedelta(days=7))
        self.assertEqual(ledger.cash,D(2000))

    def test_robotics_indices_have_distinct_direction_keys(self):
        self.assertNotEqual(direction({"fund_code":"020894","group_id":"robotics"}),
                            direction({"fund_code":"014881","group_id":"robotics"}))

    def test_flat_nav_conserves_money_and_enforces_each_position_cap(self):
        inp=FakeInputs()
        result=Ledger(inp,date(2025,1,2),date(2025,1,20)).run()
        self.assertEqual(D(result["metrics"]["final_value_cny"]),D(6200))
        self.assertEqual(result["metrics"]["time_weighted_return_pct"],0)
        self.assertEqual({e["code"] for e in result["events"] if e["reason"]=="satellite_entry"},set(inp.routes))
        for row in result["daily"]:
            total=D(row["total_value_cny"])
            values=row["position_values"]
            for code in inp.routes:self.assertLessEqual(D(values.get(code,0)),total*D(".075"))

    def test_2000_buffer_is_initial_capital_once_and_the_ongoing_reserve(self):
        inp=FakeInputs()
        inp.calendar=[date(2025,1,2)+timedelta(days=i) for i in range(40)]
        ledger=Ledger(inp,date(2025,1,2),date(2025,2,4),
                      initial_buffer_cny=2000,wallet_buffer_target_cny=2000)
        self.assertEqual(ledger.cash,D(2000))
        self.assertEqual(ledger.reserve(date(2025,1,2)),D(2000))
        result=ledger.run()
        self.assertEqual([c.amount_cny for c in ledger.contributions],[D(7000),D(5000)])
        self.assertEqual(D(result['metrics']['contributions_cny']),D(12000))
        self.assertEqual(D(result['metrics']['final_value_cny']),D(12000))
        self.assertEqual(ledger.cash,D(result['daily'][-1]['available_cash_cny']))

    def test_default_core_A_C_purchases_are_independent(self):
        inp=FakeInputs();when=date(2025,1,10)
        ledger=Ledger(inp,when,date(2025,1,20))
        self.assertTrue(ledger.submit_buy('017641',D(10),when,'core_dca'))
        self.assertTrue(ledger.submit_buy('019305',D(10),when,'core_dca'))
        self.assertEqual(sum(o['amount'] for o in ledger.orders),D(20))

    def test_redemption_proceeds_cannot_be_spent_until_arrival(self):
        inp=FakeInputs(); when=date(2025,1,10)
        ledger=Ledger(inp,when,date(2025,1,20))
        ledger.cash=D(0)
        ledger.lots=[Lot("006932",date(2024,1,1),date(2024,1,2),D(1000),D(1))]
        ledger.submit_sell("006932",D(1000),when,"funding")
        self.assertEqual(ledger.cash,0)
        ledger.price_orders(when)
        self.assertEqual(ledger.cash,0)
        self.assertEqual(sum(v for _,v in ledger.receivables),1000)
        self.assertFalse(ledger.submit_buy("020894",D(1000),when,"entry"))
        ledger.settle(when+timedelta(days=6));self.assertEqual(ledger.cash,0)
        ledger.settle(when+timedelta(days=7));self.assertEqual(ledger.cash,1000)

    def test_unconfirmed_lot_cannot_be_redeemed_or_marked_with_unknown_shares(self):
        inp=FakeInputs(); when=date(2025,1,10)
        ledger=Ledger(inp,when,date(2025,1,20))
        ledger.lots=[Lot("006932",when,when+timedelta(days=2),D(1000),D(1))]
        self.assertEqual(ledger.submit_sell("006932",D(1000),when,"funding"),0)

    def test_in_transit_funding_prevents_duplicate_bond_redemptions(self):
        inp=FakeInputs();when=date(2025,1,10)
        ledger=Ledger(inp,when,date(2025,1,20))
        ledger.receivables=[(when+timedelta(days=7),D(1000))]
        ledger.lots=[Lot("006932",date(2024,1,1),date(2024,1,2),D(2000),D(1))]
        self.assertEqual(ledger.request_bond_funding(D(1000),D(0),when),0)
        self.assertEqual(ledger.orders,[])

    def test_decision_position_values_use_only_lagged_visible_nav(self):
        inp=FakeInputs();when=date(2025,1,10)
        inp.mark=lambda c,d:SimpleNamespace(nav=D(2) if d>=when else D(1),nav_date=d)
        ledger=Ledger(inp,when,date(2025,1,20))
        ledger.lots=[Lot("006932",date(2024,1,1),date(2024,1,2),D(1000),D(1))]
        self.assertEqual(ledger.values(when,visible=True)["006932"],1000)
        self.assertEqual(ledger.values(when)["006932"],2000)

    def test_ten_share_dividend_amount_is_divided_by_ten(self):
        html='<table><tr><th>除息日</th><th>每10份分红</th></tr><tr><td>2024-10-17</td><td>每10份派现金0.5700元</td></tr></table>'
        rows=parse_html(html,"009051",__import__('datetime').datetime.now(__import__('datetime').timezone.utc))
        self.assertEqual(rows[0].cash_per_share,D(".057"))
