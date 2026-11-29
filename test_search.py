from search_tools import google_search       # import our search function

claim = "5G mobile towers spread the coronavirus"   # a test claim
results = google_search(claim)                      # run the search

print(f"Found {len(results)} results\n")            # how many came back
for i, r in enumerate(results):                     # loop through each result
    print(f"[{i}] {r['title']}")                    # title
    print(f"    {r['url']}")                        # link
    print(f"    {r['snippet']}\n")                  # preview text