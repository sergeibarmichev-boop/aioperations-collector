from collector import scope


def test_tracks():
    assert scope.track("agentic_engineer") == "eng"
    for f in scope.OPERATIONS_FAMILIES:
        assert scope.track(f) == "ops"
    assert scope.track(None) == "ops"


def test_sql_fragments_mention_confidence_and_family():
    assert "confidence" in scope.DATASET_SQL
    assert "agentic_engineer" in scope.OPERATIONS_SQL and "agentic_engineer" in scope.ENGINEERING_SQL
    assert str(scope.MIN_CONFIDENCE) in scope.DATASET_SQL


def test_reviewed_keep_passes_the_bar():
    assert "scope_reviews" in scope.DATASET_SQL and "keep" in scope.DATASET_SQL


def test_role_key_reads_ops_and_operations_as_one_word():
    a = scope.role_key("Fictiv", "AI Ops Engineer", None)
    assert a == scope.role_key("Fictiv", "AI Operations Engineer", None) == "fictiv|ai operations engineer"
    assert scope.role_key("Acme", "DevOps Engineer", None) == "acme|devops engineer"


def test_role_key_merges_multi_location_copies():
    a = scope.role_key("Writer", None, "Senior AI adoption lead (West)")
    b = scope.role_key("Writer", None, "Senior AI adoption lead (East)")
    assert a == b
    assert scope.role_key("Chime", "Sr. Program Manager, AI Operations", None) != scope.role_key("Chime", "AI Operations Analyst", None)
