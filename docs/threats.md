# Threats and what protects against them

This page shows for each threat which control exists and which test proves it. It does not repeat how a control works: the
linked files do. "No test" means that nobody has proved it here; "accepted" means that the program does not protect
against it. `tests/unit/test_threats.py` checks that every named file and test exists.
The general threats are in the [core](https://github.com/JMartynov/support-agent-core/blob/main/docs/threats.md).
The plugin has [its own page](https://github.com/JMartynov/osticket-ai-bridge/blob/main/docs/threats.md).

On 2026-12-30 the main protections of each line with a test were taken out, one at a time, and at least one test named in
that line failed. Where two protections cover the same case, it may fail only when both are missing. A part
of a line that no named test covers has not been tried. A new line needs the same trial.

| Who | What can happen | What protects | Test |
| --- | --- | --- | --- |
| A wrong setting | A reply goes to a real customer | Test system **and** listed customer | `tests/emulator/test_customer_replies.py::test_only_an_allowlisted_customer_of_a_test_system_is_a_test_target`, `tests/emulator/test_customer_replies.py::test_a_real_system_checks_the_recipient_even_if_the_core_does_not_ask` |
| A wrong setting | The two keys are exchanged, and the reading key can act | The connector notices it at the start | `tests/emulator/test_connection_and_settings.py::test_exchanged_keys_are_noticed` |
| The model, through the MCP server | It uses the key for approved actions | The key has its own variable; the server does not start with it | `tests/emulator/test_question_to_reply.py::test_the_server_does_not_start_with_the_action_key` |
| Anybody who reads the log or an error | They see texts or keys | Neither is logged; an error does not lead to the request | `tests/emulator/test_adapter.py::test_logs_hold_neither_texts_nor_ids_nor_keys`, `tests/emulator/test_client.py::test_errors_do_not_lead_to_the_request_with_the_key` |
| A ticket of a department without a rule | Engineers see it who should not | It gets a scope of its own that nobody has | `tests/emulator/test_merged_tickets.py::test_a_department_without_a_scope_is_another_scope`, `tests/emulator/test_adapter.py::test_scope_of_a_department` |
| A mistake in the emulator | Tests pass although a real osTicket behaves differently | The same tests run on both, when a person starts them; the weekly job for it has not run on GitHub yet | `tests/stand/endpoints/test_real_osticket.py::test_real_osticket_and_the_emulator_answer_the_same` |
| A typed server name or folder | It becomes an option of `ssh` or a command on the server | Only a strict pattern is accepted | `tests/unit/test_server_setup.py::test_a_target_is_never_an_option_or_a_command`, `tests/unit/test_server_setup.py::test_a_folder_is_never_a_command` |
| Somebody who sees the screen during the setup | They read the connection code | It is cut out of what the server says | `tests/unit/test_server_setup.py::test_the_code_is_never_shown_while_the_script_runs` |
