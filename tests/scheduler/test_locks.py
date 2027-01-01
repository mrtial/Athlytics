import threading

import pytest

from core.scheduler.locks import ProviderBusyError, provider_lock


def test_a_second_holder_gives_up_after_its_timeout():
    with provider_lock("garmin"):
        with pytest.raises(ProviderBusyError):
            with provider_lock("garmin", timeout=0.05):
                pass


def test_providers_do_not_block_each_other():
    with provider_lock("garmin"):
        with provider_lock("tonal", timeout=0.05):
            pass


def test_the_lock_is_released_after_an_exception():
    with pytest.raises(RuntimeError):
        with provider_lock("garmin"):
            raise RuntimeError("boom")

    with provider_lock("garmin", timeout=0.05):
        pass


def test_without_a_timeout_it_waits_for_its_turn():
    order = []

    def waiter():
        with provider_lock("garmin"):
            order.append("waiter")

    with provider_lock("garmin"):
        thread = threading.Thread(target=waiter)
        thread.start()
        thread.join(timeout=0.1)
        order.append("holder")
    thread.join(timeout=2)

    assert order == ["holder", "waiter"]


def test_an_unknown_provider_is_a_programming_error():
    with pytest.raises(KeyError):
        with provider_lock("gramin"):
            pass
