# Applied Mathematics: Matrices and Complex Numbers

## Matrices

A matrix is a rectangular array of numbers arranged in rows and columns. An m x n matrix has m rows and n columns. Two matrices can be multiplied only when the number of columns of the first equals the number of rows of the second, and matrix multiplication is not commutative in general.

The identity matrix is a square matrix with ones on the main diagonal and zeros elsewhere. Multiplying any matrix by the identity matrix leaves it unchanged.

## Determinants and inverses

The determinant is a number computed from a square matrix. For a 2 x 2 matrix with rows (a, b) and (c, d), the determinant is ad - bc. A square matrix has an inverse if and only if its determinant is not zero. A matrix with determinant zero is called singular.

## Rank and linear systems

The rank of a matrix is the maximum number of linearly independent rows or columns. A system of linear equations AX = B is consistent when the rank of A equals the rank of the augmented matrix [A | B]. If that common rank also equals the number of unknowns, the system has a unique solution.

## Eigenvalues and eigenvectors

An eigenvector of a square matrix A is a non-zero vector v that A only scales: Av = λv. The scalar λ is the eigenvalue. Eigenvalues are the roots of the characteristic equation det(A - λI) = 0. The Cayley-Hamilton theorem states that every square matrix satisfies its own characteristic equation.

## Complex numbers

A complex number has the form a + bi, where i is the imaginary unit with i^2 = -1. The modulus of a + bi is the square root of a^2 + b^2, and its argument is the angle it makes with the positive real axis.

In polar form a complex number is written r(cos θ + i sin θ). De Moivre's theorem states that (cos θ + i sin θ)^n = cos nθ + i sin nθ, which makes powers and roots of complex numbers easy to compute.
