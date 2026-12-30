# Threats and what protects against them

This page shows for each threat which control exists and which test proves it. It does not repeat how a control works: the
linked files do. "No test" means that nobody has proved it here; "accepted" means that the program does not protect
against it. `tests/unit/test_threats.py` checks that every named file and test exists.
The general threats are in the [core](https://github.com/JMartynov/support-agent-core/blob/main/docs/threats.md).
The plugin has [its own page](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/threats.md).

| Who | What can happen | What protects | Test |
| --- | --- | --- | --- |
| A wrong setting | A reply goes to a real customer | Test system **and** listed customer | `tests/emulator/test_customer_replies.py::test_only_an_allowlisted_customer_of_a_test_system_is_a_test_target` |
| A wrong setting | The two keys are exchanged, and the reading key can act | The connector notices it at the start | `tests/emulator/test_connection_and_settings.py::test_exchanged_keys_are_noticed` |
| The model, through the MCP server | It uses the key for approved actions | The key has its own variable; the server does not start with it | `tests/emulator/test_question_to_reply.py::test_the_server_does_not_start_with_the_action_key` |
| Anybody who reads the log or an error | They see texts or keys | Neither is logged; an error does not lead to the request | `tests/emulator/test_adapter.py::test_logs_hold_neither_texts_nor_ids_nor_keys` |
| A ticket of a department without a rule | Engineers see it who should not | It gets a scope of its own that nobody has | `tests/emulator/test_merged_tickets.py::test_a_department_without_a_scope_is_another_scope` |
| A mistake in the emulator | Tests pass although a real osTicket behaves differently | The same tests run on both, when a person starts them; the weekly job for it has not run yet | `tests/stand/endpoints/test_real_osticket.py::test_real_osticket_and_the_emulator_answer_the_same` |
