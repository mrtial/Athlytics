import pytest

from app.login_throttle import LoginThrottle


class _Clock:
    now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return _Clock()


@pytest.fixture
def throttle(clock):
    return LoginThrottle(clock=clock)


def _fail(throttle, times):
    for _ in range(times):
        throttle.record_failure()


def test_locks_on_the_tenth_failure(throttle):
    _fail(throttle, 9)
    assert throttle.is_locked() is False
    _fail(throttle, 1)
    assert throttle.is_locked() is True


def test_unlocks_fifteen_minutes_after_the_last_failure(throttle, clock):
    _fail(throttle, 9)
    clock.now = 100
    _fail(throttle, 1)

    clock.now = 999.9
    assert throttle.is_locked() is True
    clock.now = 1000
    assert throttle.is_locked() is False


def test_starts_counting_again_after_a_lock_ends(throttle, clock):
    _fail(throttle, 10)
    clock.now = 900
    _fail(throttle, 9)
    assert throttle.is_locked() is False


def test_a_successful_login_resets_the_count(throttle):
    _fail(throttle, 9)
    throttle.record_success()
    _fail(throttle, 9)
    assert throttle.is_locked() is False


def test_old_failures_do_not_count(throttle, clock):
    _fail(throttle, 9)
    clock.now = 901
    _fail(throttle, 1)
    assert throttle.is_locked() is False
