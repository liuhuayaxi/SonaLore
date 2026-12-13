"""Test model process ownership without loading MLX or model weights."""
from tests import isolation  # noqa: F401
import asyncio
import multiprocessing
from multiprocessing.queues import Queue
import os
import queue
import signal
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sonalore_app.model_runtime import ModelManager


def synthetic_cuda_worker(path, requests, results, backend):
    from sonalore_app.local_compute import metal_lease
    from sonalore_app.model_runtime import model_worker_main

    def load_cuda(_):
        lease.assert_called_once_with(realtime=True, timeout=900)
        return None, "test CUDA", "FP16"

    with patch("sonalore_app.local_compute.metal_lease", wraps=metal_lease) as lease, \
            patch("sonalore_app.model_runtime._load_cuda", load_cuda):
        model_worker_main(path, requests, results, backend)


def ignore_termination(ready):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    ready.set()
    while True:
        time.sleep(1)


def process_double(*, stop_works=False, terminate_works=False, kill_works=True):
    state = {"alive": True}
    worker = Mock()
    worker.is_alive.side_effect = lambda: state["alive"]
    def terminate():
        if terminate_works:
            state["alive"] = False
    def kill():
        if kill_works:
            state["alive"] = False
    worker.terminate.side_effect = terminate
    worker.kill.side_effect = kill
    manager = ModelManager(Path("/not-loaded"))
    manager.worker = worker
    manager.request_queue = Mock()
    manager.result_queue = Mock()
    if stop_works:
        manager.request_queue.put.side_effect = lambda *args, **kwargs: state.update(alive=False)
    return manager, worker, state


class ModelProcessTests(unittest.TestCase):
    def test_child_exit_does_not_wait_out_the_cuda_load_timeout(self):
        manager, worker, state = process_double()
        manager.backend = "cuda"
        state["alive"] = False
        worker.exitcode = 1
        result = manager.result_queue
        result.get.side_effect = queue.Empty
        with self.assertRaisesRegex(RuntimeError, "退出码 1"):
            manager._wait_for_worker_load()
        result.get.assert_called_once()
        result.close.assert_called_once()
        self.assertIsNone(manager.worker)

    def test_graceful_exit_does_not_send_signals(self):
        manager, worker, state = process_double(stop_works=True)
        manager._stop_worker_sync()
        self.assertFalse(state["alive"])
        worker.terminate.assert_not_called()
        worker.kill.assert_not_called()
        self.assertIsNone(manager.worker)

    def test_terminate_is_enough_for_cooperative_process(self):
        manager, worker, state = process_double(terminate_works=True)
        manager._stop_worker_sync()
        self.assertFalse(state["alive"])
        worker.terminate.assert_called_once()
        worker.kill.assert_not_called()
        self.assertIsNone(manager.worker)

    def test_kill_is_used_when_terminate_does_not_stop_process(self):
        manager, worker, state = process_double()
        request, result = manager.request_queue, manager.result_queue
        manager._stop_worker_sync()
        self.assertFalse(state["alive"])
        worker.terminate.assert_called_once()
        worker.kill.assert_called_once()
        request.close.assert_called_once()
        result.close.assert_called_once()
        self.assertIsNone(manager.worker)
        self.assertIsNone(manager.request_queue)
        self.assertIsNone(manager.result_queue)

    def test_unreaped_process_retains_its_queues_and_reference(self):
        manager, worker, _ = process_double(kill_works=False)
        request, result = manager.request_queue, manager.result_queue
        with self.assertRaises(RuntimeError):
            manager._stop_worker_sync()
        self.assertIs(manager.worker, worker)
        self.assertIs(manager.request_queue, request)
        self.assertIs(manager.result_queue, result)
        request.close.assert_not_called()
        result.close.assert_not_called()

    def test_new_process_is_not_spawned_if_previous_process_did_not_exit(self):
        manager, worker, _ = process_double(kill_works=False)
        with patch("sonalore_app.model_runtime.mp.get_context") as context:
            with self.assertRaises(RuntimeError):
                manager._start_worker_sync()
            context.assert_not_called()
        self.assertIs(manager.worker, worker)

    @unittest.skipUnless(os.name == "posix", "SIGTERM/SIGKILL lifecycle is POSIX-specific")
    def test_real_process_ignoring_sigterm_is_reaped(self):
        context = multiprocessing.get_context("spawn")
        ready = context.Event()
        process = context.Process(target=ignore_termination, args=(ready,), daemon=True)
        manager = ModelManager(Path("/not-loaded"))
        try:
            process.start()
            self.assertTrue(ready.wait(5), "child did not reach its signal handler")
            manager.worker = process
            manager._stop_worker_sync()
            self.assertFalse(process.is_alive(), "live child abandoned by model manager")
            self.assertEqual(process.exitcode, -signal.SIGKILL)
            self.assertIsNone(manager.worker)
        finally:
            if process.is_alive():
                process.kill()
                process.join(timeout=5)
            process.close()


class UnloadStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_cuda_cold_start_past_three_minutes_uses_real_worker_and_lease(self):
        manager = ModelManager(Path.cwd())
        manager.backend = "cuda"
        self.addAsyncCleanup(manager.close)
        elapsed = 0
        receive = Queue.get

        def delayed_get(channel, *args, **kwargs):
            # Advance only the parent's cold-start clock, then receive the real
            # subprocess result. No GPU or three-minute sleep is needed.
            nonlocal elapsed
            if channel is manager.result_queue and elapsed < 200:
                elapsed += min(kwargs["timeout"], 200 - elapsed)
                raise queue.Empty
            return receive(channel, *args, **kwargs)

        with patch("sonalore_app.model_runtime.model_worker_main", synthetic_cuda_worker), \
                patch("sonalore_app.model_runtime.time") as clock, patch.object(Queue, "get", delayed_get):
            clock.monotonic.side_effect = lambda: elapsed
            await manager.load(force_local=True)
        self.assertEqual(manager.status, "ready", manager.detail)
        self.assertEqual(manager.load_seconds, 200)
        self.assertEqual(manager.device, "test CUDA")
        self.assertTrue(manager.worker.is_alive())

    async def test_load_timeout_reports_backend_limit_and_reaps_worker(self):
        for backend, limit in (("cuda", 900), ("mlx", 180)):
            with self.subTest(backend=backend):
                manager = ModelManager(Path.cwd())
                manager.backend = backend
                _, worker, state = process_double(terminate_works=True)
                result = Mock()
                elapsed = 0

                def no_result(timeout):
                    nonlocal elapsed
                    elapsed += timeout
                    raise queue.Empty

                result.get.side_effect = no_result
                with patch("sonalore_app.model_runtime.mp.get_context") as context, \
                        patch("sonalore_app.model_runtime.time") as clock:
                    context.return_value.Queue.side_effect = [Mock(), result]
                    context.return_value.Process.return_value = worker
                    clock.monotonic.side_effect = lambda: elapsed
                    await manager.load(force_local=True)
                self.assertEqual(manager.status, "error")
                self.assertEqual(elapsed, limit)
                self.assertIn(backend.upper(), manager.detail)
                self.assertIn(f"{limit} 秒", manager.detail)
                self.assertIn("内存", manager.detail)
                self.assertFalse(state["alive"])
                self.assertIsNone(manager.worker)

    async def test_failed_unload_does_not_claim_gpu_memory_was_released(self):
        manager, worker, _ = process_double(kill_works=False)
        with self.assertRaises(RuntimeError):
            await manager.close()
        self.assertEqual(manager.status, "error")
        self.assertIs(manager.worker, worker)
        self.assertFalse(manager._unloading)
        self.assertFalse(manager.load_lock.locked())
        self.assertFalse(manager.infer_lock.locked())

    async def test_empty_manager_can_be_closed(self):
        manager = ModelManager(Path("/not-loaded"))
        await manager.close()
        self.assertEqual(manager.status, "idle")
        self.assertIsNone(manager.worker)


if __name__ == "__main__":
    unittest.main()
