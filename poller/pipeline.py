"""The per-email chain the poller calls: classify -> extract (-> follow links) -> save."""
from poller import classifier, extractor, llm_client, progress

DRY_RUN = False   # set by the poller's --dry-run flag


def handle(email):
    """Returns the label once the email is fully handled, or None to leave it unprocessed."""
    llm_client.context["email_id"] = email.get("id")   # tags this email's model calls in the log
    try:
        return _handle(email)
    finally:
        llm_client.context.clear()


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
    return result["label"]