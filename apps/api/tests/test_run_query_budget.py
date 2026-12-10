"""Проверки объёма запросов к списку прогонов и истории выполнения."""

from sqlalchemy import event


def test_run_lists_batch_summaries_and_execution_details(call, db, published):
    for index in range(8):
        call("create_run", title=f"Прогон {index}", use_case_ids=[published["id"]])

    def measured(operation, **arguments):
        statements = []

        def capture(conn, cursor, statement, params, context, executemany):
            if statement.lstrip().lower().startswith("select"):
                statements.append(statement)

        event.listen(db.bind, "before_cursor_execute", capture)
        try:
            result = call(operation, **arguments)
        finally:
            event.remove(db.bind, "before_cursor_execute", capture)
        return result, len(statements)

    listing, list_queries = measured("list_runs", limit=3, offset=2)
    assert listing["total"] == 8
    assert listing["next_offset"] == 5
    assert len(listing["items"]) == 3
    assert all(run["summary"]["counts"]["queued"] == 2 for run in listing["items"])

    history, history_queries = measured("list_use_case_executions", use_case_id=published["id"])
    assert len(history["items"]) == 16
    assert all(row["status"] == "queued" and row["attachments"] == [] for row in history["items"])
    assert list_queries <= 6
    assert history_queries <= 7
