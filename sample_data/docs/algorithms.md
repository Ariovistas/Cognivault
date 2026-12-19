# Algorithms: Study Notes

## Measuring cost with Big-O

Big-O notation describes how the running time or memory of an algorithm grows as the input size n grows. It keeps the fastest-growing term and drops constants, so an algorithm that takes 3n + 20 steps is O(n). Common classes from fastest to slowest are O(1), O(log n), O(n), O(n log n), O(n^2) and O(2^n).

Worst-case analysis gives an upper bound for every input of size n, while average-case analysis assumes a distribution of inputs. Amortized analysis averages the cost of a sequence of operations, which is why appending to a dynamic array is O(1) amortized even though an occasional resize costs O(n).

## Searching

Linear search checks each element in turn and takes O(n) time. Binary search works only on sorted data: it compares the target with the middle element and discards half of the remaining range each step, so it takes O(log n) time.

## Sorting

Merge sort is a divide-and-conquer algorithm that splits the list in half, sorts each half recursively and merges the two sorted halves. It always takes O(n log n) time and is stable, but it needs O(n) extra memory.

Quicksort picks a pivot, partitions the list into elements smaller and larger than the pivot, and sorts each side recursively. Quicksort runs in O(n log n) time on average but degrades to O(n^2) in the worst case, for example when the pivot is always the smallest element. Choosing a random pivot makes the worst case very unlikely.

Insertion sort builds the sorted list one element at a time. It is O(n^2) in general but very fast on small or nearly sorted inputs, which is why library sorts such as Timsort use it for short runs.

## Dynamic programming

Dynamic programming solves a problem by breaking it into overlapping subproblems and storing each subproblem's answer so it is computed only once. Memoization stores results top-down in a cache, while tabulation fills a table bottom-up. Classic examples are the Fibonacci numbers, the longest common subsequence and the 0/1 knapsack problem.

## Graph algorithms

Breadth-first search (BFS) explores a graph level by level using a queue, and finds the shortest path in an unweighted graph. Depth-first search (DFS) follows one branch as deep as possible before backtracking, usually with a stack or recursion, and is used for cycle detection and topological sorting.

Dijkstra's algorithm finds the shortest paths from one source in a graph with non-negative edge weights. It repeatedly takes the closest unvisited vertex from a priority queue and relaxes its outgoing edges. With a binary heap it runs in O((V + E) log V) time. When edges can have negative weights, the Bellman-Ford algorithm is used instead.
