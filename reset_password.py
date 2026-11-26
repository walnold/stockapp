"""User recovery and set-up from the command line – kept for the commands people already know; manage.py does the work
(and has more: python manage.py --help). Works with the configured database (DATABASE_URL, or data/stock.db).

  python reset_password.py list                         = manage.py user list
  python reset_password.py reset USERNAME               = manage.py user reset USERNAME
  python reset_password.py admin USERNAME --name "Full Name" [--restaurant KLG]
                                                        = manage.py user add USERNAME --role admin …
  python reset_password.py user USERNAME --name "Full Name" --role controller --restaurant KLG --bars "Main,Garden"
                                                        = manage.py user add USERNAME …
Older forms still work:  reset_password.py (= list)   reset_password.py dg (= reset)   reset_password.py dg --new-admin "Name"."""
import sys
import manage

argv = sys.argv[1:]
if not argv:
    argv = ["list"]
elif argv[0] in ("-h", "--help"):
    print(__doc__); sys.exit(0)
elif argv[0] not in ("list", "reset", "admin", "user"):
    if "--new-admin" in argv:
        i = argv.index("--new-admin")
        argv = ["admin", argv[0], "--name", argv[i + 1] if len(argv) > i + 1 else argv[0]]
    else:
        argv = ["reset", argv[0]]

cmd, rest = argv[0], argv[1:]
if cmd == "list":
    sys.exit(manage.main(["user", "list"]))
if cmd == "reset":
    sys.exit(manage.main(["user", "reset"] + rest))
if cmd == "admin":
    sys.exit(manage.main(["user", "add"] + rest + ["--role", "admin"]))
sys.exit(manage.main(["user", "add"] + rest))
