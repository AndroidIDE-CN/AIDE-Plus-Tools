"""出错时给人看的异常：命令行只打印消息，不打印调用栈。"""


class PackagerError(Exception):
    pass


class NotFound(PackagerError):
    """HTTP 404：有的查询允许没有结果"""
