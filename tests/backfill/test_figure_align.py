import unittest

from backfill import figure_align as fa

SHA = "sha256:" + "a" * 64
T = {1: "Input Port Queuing and Head-of-the-Line (HOL) Blocking",
     2: "Output Port Queuing, Drop Policies, and Scheduling",
     3: "Output port queuing and buffer overflow",
     6: "Packet Scheduling: Overview and FCFS",
     7: "Priority Scheduling Policy and Packet Service Order",
     8: "Scheduling policies: round robin",
     9: "Scheduling policies: weighted fair queueing (WFQ)"}
PAGES = {f"{SHA}:p{n:06d}": {"title": t} for n, t in T.items()}


def fig(n, cap):
    return {"page_id": f"{SHA}:p{n:06d}", "caption": cap}


class AlignTest(unittest.TestCase):
    def test_shifted_scheduling_captions_realign(self):
        got = fa.align([
            fig(3, "Head-of-Line (HOL) blocking in input-queued switches when output ports contend."),
            fig(7, "FIFO packet scheduling and departure timeline under varying arrival times."),
            fig(8, "Priority scheduling architecture: incoming packets classified into distinct queues."),
            fig(9, "Round-robin / Weighted Fair Queuing (WFQ) multiplexing across classified queues."),
        ], PAGES)
        self.assertEqual([int(f["page_id"][-6:]) for f in got], [1, 6, 7, 9])

    def test_correct_figures_untouched(self):
        figs = [fig(1, "HOL blocking at input ports"),
                fig(9, "Weighted fair queueing (WFQ) weights")]
        self.assertEqual(fa.align(figs, PAGES), figs)


if __name__ == "__main__":
    unittest.main()
