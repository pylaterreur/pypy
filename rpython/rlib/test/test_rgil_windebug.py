from __future__ import print_function

# DEBUG (fork-only branch): run the program of
# test_yield_thread_lets_the_waiting_threads_go_first many times, idle and
# next to busy processes, and print how the turns were ordered.

import os
import subprocess
import sys
import time

from rpython.rlib import rgil, rthread
from rpython.rlib.rarithmetic import r_uint
from rpython.translator.c.test.test_standalone import StandaloneTests
from rpython.config.translationoption import get_combined_translation_config

N_THREADS = 4
N_TURNS = 300
MAIN = N_THREADS     # the main thread's mark in 'order'


def expand(rle):
    order = []
    for item in rle.split():
        t, n = item.split('x')
        order += [int(t)] * int(n)
    return order


def longest_wait(order, skip):
    # as in test_rgil.py, on the turns of the worker threads only
    order = [t for t in order if t != MAIN]
    last = [-1] * N_THREADS
    longest = 0
    for i in range(skip, len(order)):
        t = order[i]
        if last[t] >= 0:
            longest = max(longest, i - last[t] - 1)
        last[t] = i
    return longest


def describe(out, skip):
    lines = out.splitlines()
    rle = [l for l in lines if l and l[0].isdigit()][0]
    dbg = [l for l in lines if l.startswith('gil-debug')]
    order = expand(rle)
    workers = [t for t in order if t != MAIN]
    # number of worker turns before each mark of the main thread
    marks = []
    n = 0
    for t in order:
        if t == MAIN:
            marks.append(n)
        else:
            n += 1
    first = [workers.index(t) for t in range(N_THREADS)]
    items = rle.split()
    short = ' '.join(items[:40]) + (' ...(%d runs)' % len(items) if len(items) > 40 else '')
    return ('longest_wait=%d turns=%d main_marks_after=%s first_turn=%s runs=%d\n'
            '    %s\n    %s' % (longest_wait(order, skip), len(workers), marks, first,
                                len(items), short, dbg[0] if dbg else 'no gil-debug line'))


def burners(n):
    return [subprocess.Popen([sys.executable, '-c', 'while 1: pass'])
            for i in range(n)]


class TestWinDebug(StandaloneTests):
    gc = 'minimark'
    gcrootfinder = 'shadowstack'

    def build(self, barrier):
        class Glob:
            def __init__(self):
                self.my_locks = []
                self.n_threads = 0
                self.main_waiting = False
                self.order = []
                self.sink = r_uint(0)
        glob = Glob()

        def spin(n):
            x = r_uint(n)
            for i in range(n):
                x = x * r_uint(1103515245) + r_uint(12345)
            return x

        def take_turns():
            thread_index = glob.n_threads
            glob.n_threads += 1
            if barrier:
                while glob.n_threads < N_THREADS or not glob.main_waiting:
                    rgil.yield_thread()
            x = r_uint(0)
            for i in range(N_TURNS):
                glob.order.append(thread_index)
                x += spin(10000)     # holding the GIL for a while
                rgil.yield_thread()
            glob.sink += x
            glob.my_locks[thread_index].release()

        def main(argv):
            for j in range(N_THREADS):
                lock = rthread.allocate_lock()
                lock.acquire(True)
                glob.my_locks.append(lock)
            for j in range(N_THREADS):
                rthread.start_new_thread(take_turns, ())
                glob.order.append(MAIN)
            glob.main_waiting = True
            for j in range(N_THREADS):
                glob.my_locks[j].acquire(True)
            out = []
            prev = -1
            count = 0
            for t in glob.order:
                if t == prev:
                    count += 1
                else:
                    if prev >= 0:
                        out.append("%dx%d" % (prev, count))
                    prev = t
                    count = 1
            out.append("%dx%d" % (prev, count))
            print(" ".join(out))
            return 0

        self.config = get_combined_translation_config(
            overrides={"translation.thread": True})
        t, cbuilder = self.compile(main)
        return str(cbuilder.executable_name)

    def run_many(self, exe, label, skip):
        env = dict(os.environ)
        env['RPY_GIL_DEBUG'] = '1'
        print()
        print(label, 'exe:', exe, 'cpus:', os.environ.get('NUMBER_OF_PROCESSORS'))
        runs = int(os.environ.get('RGIL_DEBUG_RUNS', '25'))
        busy = [int(b) for b in os.environ.get('RGIL_DEBUG_BUSY', '0,4,8').split(',')]
        for n_busy in busy:
            procs = burners(n_busy)
            time.sleep(0.5)
            try:
                zeros = bad = 0
                for i in range(runs):
                    t0 = time.time()
                    p = subprocess.Popen([exe], stdout=subprocess.PIPE, env=env)
                    out = p.communicate()[0]
                    dt = time.time() - t0
                    d = describe(out, skip)
                    lw = int(d.split()[0].split('=')[1])
                    if lw == 0:
                        zeros += 1
                    if not 0 < lw <= N_THREADS - 1:
                        bad += 1
                    print('%s busy=%d run=%d %.3fs %s' % (label, n_busy, i, dt, d))
                print('%s busy=%d: %d of %d runs with longest_wait=0, %d failing the assertion'
                      % (label, n_busy, zeros, runs, bad))
            finally:
                for q in procs:
                    q.kill()
                for q in procs:
                    q.wait()

    def test_original(self):
        self.run_many(self.build(barrier=False), 'original', skip=10 * N_THREADS)

    def test_barrier(self):
        self.run_many(self.build(barrier=True), 'barrier', skip=0)
