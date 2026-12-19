# Data Structures: Study Notes


## Stacks and queues

A stack is a linear data structure that follows the last in, first out (LIFO) rule. Items are added with push and removed with pop, and both operations happen at the same end, called the top. Stacks are used for function calls, undo features and checking balanced brackets.

A queue is a linear data structure that follows the first in, first out (FIFO) rule. Items are added at the rear with enqueue and removed from the front with dequeue. The main difference between a stack and a queue is the order of removal: a stack removes the newest item first, while a queue removes the oldest item first. Queues are used for print jobs, task scheduling and breadth-first search.

## Linked lists

A linked list is a sequence of nodes in which every node stores a value and a reference to the next node. Inserting or deleting a node takes constant time once you hold a reference to its neighbour, but reaching the k-th element takes linear time because the list has to be walked from the head. A doubly linked list also stores a reference to the previous node.

## Trees

A binary search tree is a binary tree in which every node's left subtree holds smaller keys and its right subtree holds larger keys. Search, insertion and deletion take time proportional to the height of the tree. A balanced tree keeps the height near log n, while inserting sorted data into a plain binary search tree can make it as slow as a linked list.

An inorder traversal of a binary search tree visits the keys in sorted order.

## Hash tables

A hash table stores key-value pairs in an array of buckets and uses a hash function to choose the bucket for each key. Lookups take constant time on average. A collision happens when two keys map to the same bucket; chaining keeps a small list in each bucket, while open addressing probes for another free slot.
