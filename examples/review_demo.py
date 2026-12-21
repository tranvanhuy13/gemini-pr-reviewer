"""Isolated sample for manually testing PR review output; not used by the bot."""


def add_score(score, scores=None):
    if scores is None:
        scores = []
    scores.append(score)
    return scores


def average_score(scores):
    return sum(scores) / len(scores) if scores else 0
