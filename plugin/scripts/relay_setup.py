#!/usr/bin/env python3
"""Claude Relay 로컬 설정.

  relay_setup.py --server https://relay.example.com --token rly_xxx     # 서버·토큰 저장 (토큰은 이 파일에만, 권한 600)
  relay_setup.py --bind ~/work/my-app my-app [--no-share]     # 폴더 → 프로젝트 매핑
  relay_setup.py --unbind ~/work/my-app
  relay_setup.py --show
"""
import argparse, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relay_lib as R

ap = argparse.ArgumentParser()
ap.add_argument("--server"); ap.add_argument("--token")
ap.add_argument("--bind", nargs=2, metavar=("DIR", "PROJECT")); ap.add_argument("--no-share", action="store_true")
ap.add_argument("--unbind", metavar="DIR"); ap.add_argument("--show", action="store_true")
a = ap.parse_args()
cfg = R.load_config()
if a.server: cfg["server"] = a.server.rstrip("/")
if a.token: cfg["token"] = a.token
if a.server or a.token:
    R.save_config(cfg)
    try:
        me = R.api(cfg, "GET", "/api/me")
        print(f"연결 확인: {me['name']} ({me['display']}) @ {cfg['server']}")
    except R.RelayError as e:
        print(f"저장했지만 연결 확인 실패: {e}")
if a.bind:
    print("매핑:", R.bind_dir(cfg, a.bind[0], a.bind[1], not a.no_share), "→", a.bind[1])
if a.unbind:
    root = os.path.realpath(os.path.expanduser(a.unbind))
    print("해제" if cfg["projects"].pop(root, None) else "매핑 없음", root); R.save_config(cfg)
if a.show or not any([a.server, a.token, a.bind, a.unbind]):
    print("설정 파일:", R.CONFIG_PATH)
    print("서버:", cfg.get("server", "(없음)"), "/ 토큰:", "있음" if cfg.get("token") else "없음")
    for k, v in cfg.get("projects", {}).items():
        e = R.mapping_entry(v); print(f"  {k} → {e['project']}{'' if e['share_files'] else ' (파일 공유 끔)'}")
