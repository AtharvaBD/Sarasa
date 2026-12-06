"""The per-email chain the poller calls: classify -> extract (-> follow links) -> save -> rank."""
from poller import classifier, extractor, llm_client, progress, ranker

DRY_RUN = False   # set by the poller's --dry-run flag


def handle(email):
    """Returns the label once the email is fully handled, or None to leave it unprocessed."""
    llm_client.context["email_id"] = email.get("id")   # tags this email's model calls in the log
    try:
        return _handle(email)
    finally:
        llm_client.context.clear()


def _rank_new():
    """Ranking is a bonus step: if it fails, the email still counts as handled."""
    try:
        with progress.stage("rank"):
            n = ranker.rank_new()
        if n:
            print(f"   [ranked {n} new job{'s' if n != 1 else ''}]")
    except Exception as e:
        print(f"   [rank skipped: {e}]")


def _handle(email):
    with progress.stage("classify"):
        result = classifier.classify(email)
    classifier.log_result(email, result)
    flag = " REVIEW" if result["needs_review"] else ""
    print(f"   [{result['label']} {result['confidence']:.2f}{flag}] {result['reason'][:90]}")

    if result["label"] in extractor.EXTRACT_LABELS:
        with progress.stage("extract"):
            jobs = extractor.extract(email)
        extractor.save(jobs, DRY_RUN)
        if not DRY_RUN:
            _rank_new()
    return result["label"]