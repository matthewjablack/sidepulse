from sidepulse.credit_watch import check, swap_program


def test_alerts_once_per_drop_and_rearms_after_top_up():
    alerted = False
    seen = []
    for balance in [31, 12, 9.5, 8, 7, 40, 6]:
        alert, alerted = check(balance, 10, alerted)
        seen.append(alert)
    assert seen == [False, False, True, False, False, False, True]


def test_swap_program_alternates_neighbours():
    lines = swap_program(2).splitlines()
    assert lines[1] == "#FF5A00 #FFC800 400ms none"
    assert lines[2] == "#FFC800 #FF5A00 400ms none"
    assert swap_program(8).splitlines()[1].count("#") == 8
