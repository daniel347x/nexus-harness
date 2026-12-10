"""OpenCode steering caps, as the CLI parses them (the blocked-client send itself is Mail's now, not this caller's)."""
import oc_steer as S


def test_opencode_default_cap_is_sixty_seconds_and_claude_keeps_its_default():
    assert S.OPENCODE_STEER_WAIT == 60.0
    args = S.build_parser().parse_args(["[ap:PROG01]", "--writes", "--file", "-"])
    assert args.deliver_wait == S.CLAUDE_DELIVER_WAIT == 120.0
