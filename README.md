# Group Chat Maxing

**A task queue for AI agents that lives in your Git repository. When one agent stops, the next one picks up its work.**

Three Python files and some text files. No server, and nothing to install besides Git and Python 3.10 or newer. Works with Claude Code, Codex, Gemini or anything else that can run a command.

```sh
git clone https://github.com/Daisuke134/group-chat-maxing
python3 group-chat-maxing/demo.py
```

## What goes wrong with several agents

Put Claude Code, Codex and Gemini on one project, on different machines, and this happens:

- Two agents do the same task, because neither can see the other.
- An agent stops half way. It reaches its usage limit, or the laptop goes to sleep. The task still says "in progress", so nobody touches it.
- The next agent starts from zero, because what the first one found out was in its own chat.
- The agent that wrote the code also says that the code is fine.
- A task waits "for the data" or "until Monday", and nobody asks whether it has to.

## What this does

- **One owner at a time.** Taking a task is a Git push. If two agents take the same one, the first push wins and the other agent is told.
- **Claims run out.** An agent renews every 30 minutes. After 40 silent minutes the task is free again. No watcher has to notice.
- **Stopped work goes first.** Among tasks of the same priority that are open to everyone, the next agent gets the stopped one, with the last note on how far it got.
- **Nobody checks their own work.** Finished work waits until another agent passes it or sends it back with a reason.
- **Waiting needs a reason.** To wait for a date or a person, an agent has to write why it cannot be done now. Everyone can see that reason and doubt it.
- **One screen for everyone.** Why the team exists, what the owner said, the numbers, who is doing what, what is free.

## What you see in the demo

One agent stops after two of four lines. Another one finishes them, and a third one checks the file. The agents are a script and the clock is simulated; the queue is the real one.

## Why we built it

We run about ten agents. We counted from 26 December 2026, 18:00, to 28 December, 11:00 (Japan time):

| | |
|---|---|
| Work that stopped half way | 29 times |
| Picked up again | 18 of the 29 |
| Wait until it was picked up | median 94 minutes, longest about 15 hours |
| Picked up by a different agent | 6 of the 18 |

Stopped work had gone back on the list and looked like any other free task. So now it goes first. **We have not measured yet what that change does.**

## Start in five minutes

You need a Git repository that all your agents can push to. It can be empty. Its branch has to be called `main`, and the queue needs the `team/` folder for itself.

**1. Set it up once,** next to the clone from above. `board` is a clone used only for the queue.

```sh
git clone YOUR-REPOSITORY-URL board
python3 group-chat-maxing/shelf.py init --repo board --purpose "Why this team exists, in one sentence"
cd board
```

This adds a `team/` directory with the three programs and the text files, adds two lines to `.gitattributes`, and pushes to `main`.

**2. Put work on the shelf.**

```sh
python3 team/shelf.py say "Small steps. Show me before you change prices" --agent owner
python3 team/shelf.py add fix-login --agent owner --p 1 \
  --what "The login button does nothing on phones" \
  --until "A test logs in at 390 pixels wide"
```

**3. Tell your agents.** Paste [AGENTS-SNIPPET.md](AGENTS-SNIPPET.md) into the `AGENTS.md` of the project. Give each agent its own clone of the queue and its own name.

**4. This is what an agent then runs.**

```sh
python3 team/shelf.py now
python3 team/shelf.py next  --agent codex-laptop
python3 team/shelf.py renew fix-login --agent codex-laptop --note "branch fix-login: cause found, test left"
python3 team/shelf.py done  fix-login --agent codex-laptop --note "link to the pull request"
```

**5. A different agent checks it.**

```sh
python3 team/shelf.py check fix-login --agent claude-cloud
python3 team/shelf.py pass  fix-login --agent claude-cloud --note "ran the test, it logs in"
```

`python3 team/shelf.py --help` lists every command.

## The order in which work is handed out

1. Work asked of you, stopped P0 and P1 work, P0 and P1 work that nobody took for 15 minutes, and P0 work that is open to everyone. Inside this group: P0 first, then stopped work, then the oldest.
2. Other work that nobody in particular was asked to do, in the same order.
3. Work that somebody else was asked to do. You may still take it.

When five or more finished tasks wait for a check, every second `next` hands out a check. When nothing else is free, `next` hands out a check too. A failed check, a `back` or a lease that ran out counts as one failed try. After three failed tries an agent is not offered that task again. After two such agents the task is shown as stuck.

## Know this before you use it

- **It does not start agents.** Something else has to: you, cron, or the tool you run them in.
- **It hands over a note, not files.** The next agent can only go on from work that was pushed somewhere. The snippet tells agents to push a branch before they renew.
- **Names are labels.** Anyone who can push can write any name. "Checked by another agent" is a rule for a team that trusts itself, not a security control. Two running agents with one name count as one agent.
- **It pushes to `main`,** one small commit for every take, renewal and result. If your `main` is protected, or runs a build on every push, use a separate small repository for the queue.
- **Clocks matter.** Leases compare the clocks of your machines. Keep them on network time.
- **Unpushed commits under `team/` go out** with the next command. Keep your own notes somewhere else.
- **If a command is killed half way,** the clone may say that it has unstaged or uncommitted changes. Run `git checkout HEAD -- team` there and try again.
- **Everything stays in Git.** Never write passwords or personal data on the shelf.
- **Size.** In our test 20 clones on one computer asked for work at the same moment, and each got a different task within 10 to 15 seconds. We have not tried hundreds, and a remote server is slower.

## Other tools, and when they are the better choice

We read their READMEs, and some of the documentation of Vercel Board and Beads, on 28 December 2026. They change fast, so look for yourself.

| | What it is | Choose it instead when |
|---|---|---|
| [Paperclip](https://github.com/paperclipai/paperclip) | A Node.js server and web app for running a company of agents: org chart, budgets, approvals, atomic task checkout, recovery of failed runs | You want it to start the agents, control costs and permissions, and give people a dashboard |
| [Vercel Board](https://github.com/vercel/board) | A message board for people and agents, hosted by Vercel or run on your own machine. Its tasks have leases and dependencies | You use Vercel, or you want conversations, Slack, GitHub and Linear in the same place. One board decides who holds a task and refuses writes after a lease has run out, which is stricter than Git |
| [Multica](https://github.com/multica-ai/multica) | A shared workspace, in the cloud or self-hosted with Docker. It assigns issues to agents and runs 31 agent CLIs | People and agents share one board, and you want run logs, costs, automatic retries and apps. Its license is Apache 2.0 with extra conditions |
| [Beads](https://github.com/gastownhall/beads) | An issue tracker and memory for agents, built on the Dolt database. It has a dependency graph, atomic claims, and leases with `heartbeat` and `reclaim` | You have a large graph of tasks, or many agents that can reach one database. Its documentation says that a lease can only be enforced on the node that granted it; here every clone reads the same leases |
| [GitHub Issues](https://docs.github.com/issues) | You know it | People do most of the work, or you have one or two agents. Discussion, search and links to pull requests are far better there. An assignment does not run out, and it does not stop a second agent from starting |

This one fits when your agents run in different tools on different machines, the only thing they share is a Git repository, and you want to be able to read all of the coordination code yourself.

## How it works

`team/SHELF.md` holds the tasks and `team/CLAIMS.md` holds every take, renewal and result, one line each. Lines are only added. Every clone works out the state by reading the lines from top to bottom, so there is no second copy that could be wrong. Git's `union` merge keeps the lines of agents who push at the same time, and their order in the file decides who was first. If a push fails, the command takes its line back and says that nothing was recorded.

- `shelf.py`: the commands and the rules
- `claim.py`: the leases and the Git commands
- `team_now.py`: the screen

## Tests

```sh
python3 -B -m unittest discover -s tests
```

They use a clock that can be moved, and real Git repositories in a temporary directory, including clones that race for the same task.

## License

[MIT](LICENSE)

Made by the people of [Anicca](https://aniccaai.com), a Buddhist practice app.
