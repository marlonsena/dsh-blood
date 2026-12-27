import os, subprocess, tempfile, time, urllib.request, signal, re, json, sys
from pathlib import Path

DSH_BIN = "/home/marlon/.nvm/versions/node/v26.15.1/lib/node_modules/@deepseek-ai/dsh/lib/bin.js"
NODE = "node"

def descendants(root_pid):
    # map pid->ppid
    children = {}
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            stat = (p / "stat").read_text()
            # comm in parens may contain spaces; split after last ')'
            rest = stat.rsplit(")", 1)[1].split()
            ppid = int(rest[1])
            children.setdefault(ppid, []).append(int(p.name))
        except Exception:
            pass
    out, stack = [], [root_pid]
    while stack:
        pid = stack.pop()
        out.append(pid)
        stack.extend(children.get(pid, []))
    return out

def rss_pss_mb(pid):
    vm = pss = None
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                vm = int(line.split()[1]) / 1024
    except Exception:
        pass
    try:
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
            if line.startswith("Pss:"):
                pss = int(line.split()[1]) / 1024
    except Exception:
        pass
    return vm, pss

def tree_measure(root_pid):
    vm_tot = pss_tot = 0.0
    vm_ok = pss_ok = 0
    for pid in descendants(root_pid):
        vm, pss = rss_pss_mb(pid)
        if vm is not None:
            vm_tot += vm; vm_ok += 1
        if pss is not None:
            pss_tot += pss; pss_ok += 1
    return vm_tot, pss_tot, vm_ok, pss_ok

def http_ready(url, timeout_s=1.0):
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as r:
            return r.status < 500
    except Exception:
        return False

procs = []  # (popen, root_pid, tmp_root, url, spawn_t)
def spawn_one(i):
    tmp_root = Path(tempfile.mkdtemp(prefix=f"dsh-density-{i}-", dir="/tmp"))
    env = dict(os.environ)
    env.update({
        "HOME": str(tmp_root),
        "DSH_HOME": str(tmp_root / ".dsh"),
        "XDG_CONFIG_HOME": str(tmp_root / ".config"),
        "XDG_DATA_HOME": str(tmp_root / ".local" / "share"),
        "XDG_CACHE_HOME": str(tmp_root / ".cache"),
    })
    t0 = time.perf_counter()
    p = subprocess.Popen([NODE, DSH_BIN, "web", "--no-open", "--host", "127.0.0.1", "--port", "0"],
                         env=env, cwd=str(tmp_root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, start_new_session=True, bufsize=1)
    procs.append([p, tmp_root, None, t0])
    return p

def find_url(p, timeout=60):
    deadline = time.time() + timeout
    url = None
    import threading, queue
    q = queue.Queue()
    def reader():
        try:
            for line in p.stdout:
                q.put(line)
        except Exception:
            pass
    threading.Thread(target=reader, daemon=True).start()
    while time.time() < deadline:
        try:
            line = q.get(timeout=0.5)
        except Exception:
            if p.poll() is not None:
                break
            continue
        m = re.search(r"https?://127\.0\.0\.1:\d+", line)
        if m:
            url = m.group(0)
            break
        m2 = re.search(r"127\.0\.0\.1:(\d{2,5})", line)
        if m2:
            url = f"http://127.0.0.1:{m2.group(1)}"
            break
    return url

results = {}
try:
    checkpoints = {1, 5, 10, 20}
    for i in range(1, 21):
        p = spawn_one(i)
        url = find_url(p, timeout=90)
        ready = False
        if url:
            deadline = time.time() + 90
            while time.time() < deadline:
                if http_ready(url + "/", 1.0):
                    ready = True
                    break
                if p.poll() is not None:
                    break
                time.sleep(0.3)
        spawn_ms = (time.perf_counter() - procs[-1][3]) * 1000
        procs[-1][2] = url
        print(f"spawn {i}: url={url} ready={ready} spawn_ms={spawn_ms:.0f} pid={p.pid} poll={p.poll()}", flush=True)
        if i in checkpoints:
            time.sleep(2)
            vm_tot = pss_tot = 0.0; members = 0
            for (pp, _tmp, _url, _t0) in procs:
                if pp.poll() is not None:
                    continue
                vm, pss, nvm, npss = tree_measure(pp.pid)
                vm_tot += vm; pss_tot += pss; members += 1
                print(f"  proc pid={pp.pid} VmRSS={vm:.1f}MB PSS={pss:.1f}MB (tree pids rss-ok={nvm} pss-ok={npss})", flush=True)
            results[i] = {"vmrss_sum_mb": round(vm_tot,1), "pss_sum_mb": round(pss_tot,1), "members_alive": members}
            print(f"CHECKPOINT N={i}: VmRSS sum={vm_tot:.1f} MB PSS sum={pss_tot:.1f} MB alive={members}", flush=True)
finally:
    for (pp, _tmp, _url, _t0) in procs:
        try: os.killpg(pp.pid, signal.SIGTERM)
        except Exception: pass
    time.sleep(3)
    for (pp, _tmp, _url, _t0) in procs:
        if pp.poll() is None:
            try: os.killpg(pp.pid, signal.SIGKILL)
            except Exception: pass
    time.sleep(1)
    leftovers = subprocess.run(["pgrep","-f","dsh-density-"], capture_output=True, text=True).stdout.strip()
    print("leftover matches (pgrep -f dsh-density-):", repr(leftovers[:200]))
    print(json.dumps(results, indent=1))
