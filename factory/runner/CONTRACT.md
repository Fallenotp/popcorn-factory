# Runner contract (what must be true)

C1 The next queued job starts by itself only after the one before is DONE by the door's own status (its own or its repair job's).
C2 One bot at a time. Nothing starts while an unfinished job other than the current one has live programs.
C3 No model call when there is nothing to do: off switch, empty list, broken list, all DONE, no plan, waiting, held.
C4 A job that waits for the owner (budget, GO doubt, PERSON, ALARM, bot says HOLD) is noted once and not retried until the door's state for it changes.
C5 Limits: 3 turns without change hold the job; at most 12 turns per job and 200 per UTC day (about 50 jobs at 4 turns, more than a day can hold; still an end to a runaway); each turn has a time limit; counts are saved before the turn starts.
C6 After a restart, also mid-turn, it goes on with the same job; a waiting job goes on waiting.
C7 A job never published does not start, and publish, ask, go, resume and stop are not allowed, until the root-owned new-jobs marker exists.
C8 The bot runs with the guard hooks, dontAsk, no MCP, no bypass flag, model sonnet, with door.sh's environment.
C9 The runner itself only calls the door's status, wait and stop. Stop is `stop --job J`, only when J is a listed job or its repair, the door's last result for J is DONE, a helper of J is alive, and J is not paused, in GO doubt or waiting for a person. Once per job; the runner checks the helpers ended before anything else starts. A failed stop is noted once and costs no bot turn. A refusal because the door lock is busy does not count as the try.
C11 While the door runs any other job, no model is called. A turn that ends with another job running does not count towards the 3 unchanged turns and cannot hold the job.

C12 What the latest job's helper raises about its own parts (Dot answered BLOCKED, or a part needs a person) starts one bot turn carrying that text, within one 2 minute wait. A BLOCKED that Dot says after a first answer is heard too, and a reason that comes after a bare call gets a turn of its own. It is used up only by a turn that gave an answer. Sign-in, an unreached Dot, money, a doubtful GO and alarms stay with the owner.

C13 A plan the door has published and not sent GO for is said so in the bot turn: no check, no publish, go on with answer and GO. A hold made by a turn that was not told this gets one more turn. Not said, and no hold cleared, when the read-back is unsure or sending is switched off; a turn that published the plan itself keeps its own hold. A corrected plan of a stopped job counts as not sent until its own GO.

## What really checked each clause (sh check.sh; server facts from 2027-01-01)

| Clause | Stand-in tests (test_popcorn_runner.py) | Seen on the real server |
|---|---|---|
| C1 | next_starts_by_itself, repair_job_done, unfinished_job_keeps_the_next_one_out | 2027-01-01 12:51:50Z documents turn ends after DONE; 12:52:00Z records turn 1 starts, nobody sent anything (server-runner.log) |
| C2 | other_unfinished_running_job, finished_job_with_live_helpers, second_runner | service noted "waits: sampleapp-public is still running" |
| C3 | off_switch, empty_missing_and_broken_list, all_done_and_missing_plan | no model call while waiting |
| C4 | owner_waits_noted_once, bot_hold_is_kept | not yet |
| C5 | three_turns_without_change, job_and_day_limits, turn_time_limit | not yet |
| C6 | waiting_costs_no_model_and_survives_a_restart, killed_mid_turn | 12:50:28Z restart during the documents review: same review process (498347), waiting resumed |
| C7 | new_job_is_held_and_send_commands_are_off | probe_bot.py: publish refused |
| C8 | bot_command_has_guard_and_no_bypass | probe_bot.py, probe_grep.py: allow and refuse results |
| C9 | finished_job_with_live_helpers_is_stopped_once, real_case_reindex, repair_job, stop_is_only_for_done, failed_stop_once, busy_door_lock | not yet |
| C11 | door_busy_with_any_other_job, turn_that_ends_with_the_door_busy_elsewhere | not yet |
| C12 | real_case_blocked_reply, real_case_needs_a_person, waiting_runner_sees_the_call, turn_without_an_answer, owner_only_calls (real keeper log in fixtures/) | live: repair turn started and published |
| C13 | real_case_the_turn_is_told, a_hold_made_without_knowing, after_go_or_before_publish (real job.json in fixtures/) | live: words went on to DONE, then checks and notes |
| C10 | real_answers_with_a_reason_are_waits, reasons_after_more, unusable_answer_is_followed_by_a_pause | 12:52:06Z records "WAIT (reason)" taken as a wait; the pause has not been needed live |

C10: a reason may follow WAIT, MORE or HOLD and the last mark wins; a turn with no usable mark is followed by a 5 minute pause that survives a restart.

## The whole plan (needs --plan)

C14 When the list is used up and no job runs, the next piece of the whole plan is planned and put on the list by itself. Without --plan nothing changes.
C15 No job starts from a map that misses a section, names one that is gone, or has jobs waiting for each other. A changed plan is mapped again.
C16 A job with an open gap is researched before it is written. An answer carries its source. A question for the owner holds that job and what needs it, nothing else.
C17 "the whole plan is built" is said only when every job on the map is DONE and nothing waits for the owner. Sections left out as not software are counted in the same line.
C18 A planning turn can search the web and run the door's status and check. It cannot publish, ask or send. Its turns count towards the same limits. It can write the map and the plan of its own job, nothing else. Only the runner or a person puts a job on the list. The guard and the tool list both hold it to this.
C19 A section counts as built only by the job that was written for it. The runner keeps that record where the bot cannot write. A job from before the map earns no credit.
C21 A plan's tests run shut in: no home folder, no keys, no chat, no network. Where Linux cannot do that, the check refuses the plan.
C20 Before it plans, the runner fetches the newest plan and code. If it cannot, it plans nothing and says so.
C22 Only money, account, design, legal and public matters may wait for the owner, and the gap says which. A technical choice nothing settles is made by Popcorn, with its reason as the source.

Tests: class WholePlan in test_popcorn_runner.py, with a stand-in door and bot, and factory/planner/test_plan_map.py. Not yet seen on a real server.
