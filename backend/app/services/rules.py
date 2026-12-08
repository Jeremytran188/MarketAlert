from ..schemas import Condition


def qualifies(condition, target, current, previous=None):
    if condition == Condition.CLOSE_ABOVE:
        return current > target
    if condition == Condition.CLOSE_BELOW:
        return current < target
    if condition == Condition.CROSSING_UP:
        return previous is not None and previous <= target < current
    if condition == Condition.CROSSING_DOWN:
        return previous is not None and previous >= target > current
    raise ValueError("Unknown alert condition")
