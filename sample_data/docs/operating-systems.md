# Operating Systems: Study Notes


## Processes and threads

A process is a program in execution, with its own address space, open files and at least one thread. A thread is the smallest unit of execution that the scheduler runs; threads of the same process share memory, which makes communication fast but requires synchronisation.

The process control block stores the state of a process, including its program counter, registers, scheduling priority and memory information. A context switch saves one process control block and loads another.

## CPU scheduling

First-come, first-served scheduling runs processes in the order they arrive and never preempts them. It is simple, but one long job can make short jobs wait, which is called the convoy effect.

Shortest job first scheduling picks the process with the smallest next CPU burst. It gives the minimum average waiting time, but it needs an estimate of burst length and can starve long jobs.

Round robin scheduling gives every ready process a fixed time slice, called a quantum, in turn. When the quantum ends the running process is preempted and moved to the back of the ready queue. Round robin gives good response time for interactive systems; a very small quantum causes too many context switches, while a very large quantum behaves like first-come, first-served.

## Deadlock

Deadlock is a state in which a set of processes each wait for a resource held by another process in the set, so none of them can continue. Four conditions must hold together for deadlock: mutual exclusion, hold and wait, no preemption and circular wait. The banker's algorithm avoids deadlock by granting a request only when the system stays in a safe state.

## Memory management

Paging divides physical memory into fixed-size frames and each process's logical memory into pages of the same size. The page table maps page numbers to frame numbers. Virtual memory lets a process run when only part of it is in RAM; a page fault occurs when the process touches a page that is not currently loaded.
