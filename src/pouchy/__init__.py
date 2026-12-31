"""Pouchy 仓鼠管家。"""

import logging

__version__ = "0.1.0"

# 库本身不输出日志；日志任务在 pouchy 记录器上挂载本地日志处理器即可接住
# 占用检测降级等提示，未挂载时由命令行通过可见渠道输出。
logging.getLogger("pouchy").addHandler(logging.NullHandler())
