"""opscore — L2 排程框架＋L3 交付框架（骨架，SPEC 於 P4 定稿）。

規劃（REBUILD-PLAN §3.3/§3.4）：
- opscore.scheduler：task_registry(→Hermes cron)／run_slot(讓路)／
  fsm+journal(崩潰收尾)／watchdog 引擎／cooldown（接 L0 state()）
- opscore.delivery：Message／router(routing.yaml 單點)／renderers／
  sender／compliance_gate（白名單外拒送不靜默改道）
"""
__version__ = "0.1.0"
