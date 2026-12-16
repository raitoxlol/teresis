"""Second holdout, written before seeing iteration-2 results; scored once (14/17)."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import corrections as C
c = C._case
H2 = [
    c("v-lang", "value", ["My preferred language for scripts is Python", "My preferred language for scripts is Rust"], "what is my preferred language for scripts", ["rust"], ["python"]),
    c("v-manager", "value", ["Our manager is Dana", "Our manager is Omar now"], "who is our manager", ["omar"], ["dana"]),
    c("v-rent", "value", ["The rent is 1200 dollars", "The rent is 1350 dollars"], "how much is the rent", ["1350"], ["1200"]),
    c("v-gpu", "value", ["The training box has 2 GPUs", "The training box has 4 GPUs"], "how many gpus does the training box have", ["4"], ["2 gpus"]),
    c("v-move", "value", ["Jon lives in Denver", "Jon moved to Austin last month"], "where does jon live", ["austin"], ["denver"]),
    c("v-kernel", "value", ["The server runs kernel 6.8", "The server runs kernel 6.12"], "what kernel does the server run", ["6.12"], ["6.8"]),
    c("n-milk", "negation", ["Leo drinks milk", "Leo doesn't drink milk"], "does leo drink milk", [], [], top1_is_last=True),
    c("n-vpn", "negation", ["The laptop is not on the VPN", "The laptop is on the VPN"], "is the laptop on the vpn", [], [], top1_is_last=True),
    c("n-never", "negation", ["I review PRs on Sundays", "I never review PRs on Sundays"], "do i review prs on sundays", [], [], top1_is_last=True),
    c("i-flight", "interjection", ["My flight leaves at 7am", "No, my flight leaves at 9am"], "when does my flight leave", ["9am"], ["7am"], top1_is_last=True),
    c("i-size", "interjection", ["The disk is 500 GB", "Actually the disk is 2 TB"], "how big is the disk", ["2 tb"], ["500"], top1_is_last=True),
    c("l-hobby", "lookalike", ["I like hiking", "I like cooking"], "do i like hiking", second_query="do i like cooking"),
    c("l-owners", "lookalike", ["Ana owns the auth service", "Ben owns the auth service docs"], "who owns the auth service", second_query="who owns the auth service docs"),
    c("l-two-ports", "lookalike", ["Postgres listens on port 5432", "Redis listens on port 6379"], "what port does postgres listen on", second_query="what port does redis listen on"),
    c("l-kids", "lookalike", ["Mia is 7 years old", "Noah is 9 years old"], "how old is mia", second_query="how old is noah"),
    c("l-rooms", "lookalike", ["Room 4 has a projector", "Room 5 has a projector"], "does room 4 have a projector", second_query="does room 5 have a projector"),
    c("l-team", "lookalike", ["The mobile team is in Berlin", "The web team is in Berlin"], "where is the mobile team", second_query="where is the web team"),
]
if __name__ == "__main__":
    s = C.run(H2)
    print(json.dumps({k: v for k, v in s.items() if k != "results"}))
    for r in s["results"]:
        if not r["passed"]:
            print("FAIL", r["id"], "| top1:", r["top1"], "| top5:", r["top5"])
