"""Main entry point for UDTF registration"""

import argparse
import kmeans_udtf


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--schema", required=True)
    parser.add_argument(
        "--action", choices=("register", "unregister"), default="register"
    )
    args = parser.parse_args()

    if args.action == "unregister":
        fn = kmeans_udtf.unregister(args.catalog, args.schema)
        print(f"Unregistered {fn}")
    else:
        fn = kmeans_udtf.register(args.catalog, args.schema)
        print(f"Registered {fn}")
