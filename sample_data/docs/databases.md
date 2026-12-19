# Database Systems: Study Notes

## The relational model

A relational database stores data in tables made of rows and columns. A primary key is a column, or set of columns, whose value uniquely identifies each row. A foreign key is a column that refers to the primary key of another table and keeps the two tables consistent.

## Normalization

Normalization is the process of organising tables to reduce duplicated data and update anomalies. First normal form (1NF) requires every column to hold a single atomic value. Second normal form (2NF) also requires every non-key column to depend on the whole primary key, not just part of it. Third normal form (3NF) further requires that non-key columns do not depend on other non-key columns.

## SQL joins

An inner join returns only the rows that have matching values in both tables. A left join returns every row from the left table and the matching rows from the right table, filling the gaps with NULL. A full outer join returns all rows from both tables.

## Indexes

An index is a separate data structure, usually a B-tree, that lets the database find rows without scanning the whole table. Indexes make reads on the indexed columns much faster but slow down inserts and updates, because every index must be updated too.

## Transactions and ACID

A transaction is a group of operations that the database treats as one unit of work. ACID stands for atomicity, consistency, isolation and durability. Atomicity means a transaction happens completely or not at all. Consistency means a transaction moves the database from one valid state to another. Isolation means concurrent transactions do not see each other's partial work. Durability means that once a transaction commits, its changes survive a crash.

Isolation levels trade safety for speed. Read committed prevents dirty reads, repeatable read also prevents non-repeatable reads, and serializable makes concurrent transactions behave as if they ran one after another.

## Write-ahead logging

Write-ahead logging (WAL) records every change in a log before it is applied to the data files. After a crash, the database replays the log to restore committed transactions and undo incomplete ones. SQLite, PostgreSQL and many other systems use a write-ahead log.
