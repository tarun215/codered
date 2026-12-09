       IDENTIFICATION DIVISION.
       PROGRAM-ID. INTEREST-TAX.
       AUTHOR. TRACE VERIFIER SAMPLE.
      *>----------------------------------------------------------------
      *> Synthetic OPEN-SOURCE sample (MIT). A monthly interest and
      *> withholding-tax calculation for a fixed-width batch feed.
      *> It deliberately contains a dead late-penalty paragraph so the
      *> verifier can demonstrate an UNTESTED function verdict.
      *>----------------------------------------------------------------
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT INPUT-FILE  ASSIGN TO WS-IN-FILE
               ORGANIZATION IS LINE SEQUENTIAL.
           SELECT OUTPUT-FILE ASSIGN TO WS-OUT-FILE
               ORGANIZATION IS LINE SEQUENTIAL.

       DATA DIVISION.
       FILE SECTION.
       FD  INPUT-FILE.
       01  INPUT-RECORD              PIC X(80).
       FD  OUTPUT-FILE.
       01  OUTPUT-RECORD             PIC X(90).

       WORKING-STORAGE SECTION.
       01  WS-FILES.
           05 WS-IN-FILE             PIC X(256).
           05 WS-OUT-FILE            PIC X(256).
       01  WS-FLAGS.
           05 WS-EOF                 PIC X VALUE "N".
           05 WS-VALID               PIC X VALUE "Y".
           05 WS-ERROR-CODE          PIC 9 VALUE 0.
       01  WS-COUNTERS.
           05 WS-READ-COUNT          PIC 9(6) VALUE ZERO.
           05 WS-OK-COUNT            PIC 9(6) VALUE ZERO.
           05 WS-ERROR-COUNT         PIC 9(6) VALUE ZERO.

       01  IN-RECORD.
           05 IN-ACCT-ID             PIC X(8).
           05 IN-CUSTOMER            PIC X(20).
           05 IN-PRINCIPAL           PIC 9(7)V99.
           05 IN-RATE                PIC 9(3)V9999.
           05 IN-TERM-MONTHS         PIC 9(3).
           05 IN-START-DATE          PIC 9(8).
           05 IN-TAX-CODE            PIC 9(1).
           05 FILLER                 PIC X(24).

       01  OUT-RECORD-GROUP.
           05 OUT-ACCT-ID            PIC X(8).
           05 OUT-CUSTOMER           PIC X(20).
           05 OUT-STATUS             PIC X(2).
           05 OUT-PRINCIPAL          PIC 9(9)V99.
           05 OUT-INTEREST           PIC 9(9)V99.
           05 OUT-TAX                PIC 9(9)V99.
           05 OUT-NET                PIC 9(9)V99.
           05 OUT-MATURITY           PIC 9(8).
           05 OUT-RATE               PIC 9(3)V9999.
           05 OUT-ERROR-CODE         PIC 9(1).

       01  WS-CALC.
           05 WS-INTEREST            PIC 9(9)V99 VALUE ZERO.
           05 WS-TAX                 PIC 9(9)V99 VALUE ZERO.
           05 WS-NET                 PIC 9(9)V99 VALUE ZERO.
           05 WS-TAX-RATE            PIC 9(2)V99 VALUE ZERO.
      *> Late settlement is a separate legacy paragraph. The batch
      *> path never calls it; the verifier must report it UNTESTED.
           05 WS-LATE-FEE            PIC 9(9)V99 VALUE ZERO.

       01  WS-DATE-WORK.
           05 WS-YEAR                PIC 9(4).
           05 WS-MONTH               PIC 9(2).
           05 WS-DAY                 PIC 9(2).
           05 WS-MAX-DAY             PIC 9(2).
           05 WS-TOTAL-MONTHS        PIC 9(7).
           05 WS-MAT-YEAR            PIC 9(4).
           05 WS-MAT-MONTH           PIC 9(2).
           05 WS-MAT-DAY             PIC 9(2).

       01  WS-MATURITY-GROUP.
           05 WS-MAT-YYYY            PIC 9(4).
           05 WS-MAT-MM              PIC 9(2).
           05 WS-MAT-DD              PIC 9(2).

       PROCEDURE DIVISION.
       0000-MAIN.
           MOVE SPACES TO WS-IN-FILE WS-OUT-FILE
           ACCEPT WS-IN-FILE FROM ENVIRONMENT "COBOL_INPUT"
           ACCEPT WS-OUT-FILE FROM ENVIRONMENT "COBOL_OUTPUT"
           IF WS-IN-FILE = SPACES
               MOVE "input.dat" TO WS-IN-FILE
           END-IF
           IF WS-OUT-FILE = SPACES
               MOVE "output.dat" TO WS-OUT-FILE
           END-IF
           OPEN INPUT INPUT-FILE
           OPEN OUTPUT OUTPUT-FILE
           PERFORM UNTIL WS-EOF = "Y"
               READ INPUT-FILE INTO IN-RECORD
                   AT END MOVE "Y" TO WS-EOF
                   NOT AT END PERFORM 1000-PROCESS-RECORD
               END-READ
           END-PERFORM
           CLOSE INPUT-FILE OUTPUT-FILE
           DISPLAY "READ=" WS-READ-COUNT
           DISPLAY "OK=" WS-OK-COUNT
           DISPLAY "ERROR=" WS-ERROR-COUNT
           STOP RUN.

      *> Rule R1: validate the fixed-width account and numeric limits.
       1000-PROCESS-RECORD.
           ADD 1 TO WS-READ-COUNT
           MOVE "Y" TO WS-VALID
           MOVE ZERO TO WS-ERROR-CODE WS-INTEREST WS-TAX WS-NET
           MOVE IN-ACCT-ID TO OUT-ACCT-ID
           MOVE IN-CUSTOMER TO OUT-CUSTOMER
           MOVE IN-PRINCIPAL TO OUT-PRINCIPAL
           MOVE IN-RATE TO OUT-RATE
           MOVE ZERO TO OUT-MATURITY
           IF IN-ACCT-ID = SPACES
               MOVE "N" TO WS-VALID
               MOVE 1 TO WS-ERROR-CODE
           ELSE
               IF IN-TERM-MONTHS < 1 OR IN-TERM-MONTHS > 360
                   MOVE "N" TO WS-VALID
                   MOVE 3 TO WS-ERROR-CODE
               ELSE
                   IF IN-RATE > 500
                       MOVE "N" TO WS-VALID
                       MOVE 3 TO WS-ERROR-CODE
                   END-IF
               END-IF
           END-IF
           IF WS-VALID = "Y"
               PERFORM 1100-VALIDATE-DATE
           END-IF
           IF WS-VALID = "Y"
               PERFORM 1200-CALCULATE-INTEREST
           END-IF
           IF WS-VALID = "Y"
               PERFORM 1300-CALCULATE-TAX
           END-IF
           IF WS-VALID = "Y"
               PERFORM 1400-CALCULATE-MATURITY
           END-IF
           IF WS-VALID = "Y"
               MOVE "OK" TO OUT-STATUS
               ADD 1 TO WS-OK-COUNT
           ELSE
               MOVE "ER" TO OUT-STATUS
               MOVE ZERO TO OUT-INTEREST OUT-TAX OUT-NET OUT-MATURITY
               ADD 1 TO WS-ERROR-COUNT
           END-IF
           MOVE WS-INTEREST TO OUT-INTEREST
           MOVE WS-TAX TO OUT-TAX
           MOVE WS-NET TO OUT-NET
           MOVE WS-ERROR-CODE TO OUT-ERROR-CODE
           MOVE OUT-RECORD-GROUP TO OUTPUT-RECORD
           WRITE OUTPUT-RECORD.

      *> Rule R2: reject impossible calendar dates, including leap days.
       1100-VALIDATE-DATE.
           MOVE IN-START-DATE(1:4) TO WS-YEAR
           MOVE IN-START-DATE(5:2) TO WS-MONTH
           MOVE IN-START-DATE(7:2) TO WS-DAY
           IF WS-MONTH < 1 OR WS-MONTH > 12 OR WS-DAY < 1
               MOVE "N" TO WS-VALID
               MOVE 2 TO WS-ERROR-CODE
           ELSE
               EVALUATE WS-MONTH
                   WHEN 1 WHEN 3 WHEN 5 WHEN 7 WHEN 8 WHEN 10 WHEN 12
                       MOVE 31 TO WS-MAX-DAY
                   WHEN 4 WHEN 6 WHEN 9 WHEN 11
                       MOVE 30 TO WS-MAX-DAY
                   WHEN 2
                       IF FUNCTION MOD(WS-YEAR, 400) = 0
                          OR (FUNCTION MOD(WS-YEAR, 4) = 0
                              AND FUNCTION MOD(WS-YEAR, 100) NOT = 0)
                           MOVE 29 TO WS-MAX-DAY
                       ELSE
                           MOVE 28 TO WS-MAX-DAY
                       END-IF
               END-EVALUATE
               IF WS-DAY > WS-MAX-DAY
                   MOVE "N" TO WS-VALID
                   MOVE 2 TO WS-ERROR-CODE
               END-IF
           END-IF.

      *> Rule R3: simple monthly interest, rounded half-up to cents.
       1200-CALCULATE-INTEREST.
           COMPUTE WS-INTEREST ROUNDED =
               IN-PRINCIPAL * IN-RATE * IN-TERM-MONTHS / 1200
           .

      *> Rule R4: tax code selects 0%, 5%, 18.5% or 30% withholding.
       1300-CALCULATE-TAX.
           EVALUATE IN-TAX-CODE
               WHEN 0 MOVE 0 TO WS-TAX-RATE
               WHEN 1 MOVE 5 TO WS-TAX-RATE
               WHEN 2 MOVE 18.50 TO WS-TAX-RATE
               WHEN 3 MOVE 30 TO WS-TAX-RATE
               WHEN OTHER
                   MOVE "N" TO WS-VALID
                   MOVE 4 TO WS-ERROR-CODE
           END-EVALUATE
           IF WS-VALID = "Y"
               COMPUTE WS-TAX ROUNDED = WS-INTEREST * WS-TAX-RATE / 100
               COMPUTE WS-NET = IN-PRINCIPAL + WS-INTEREST - WS-TAX
           END-IF.

      *> Rule R5: add calendar months, clamp to the destination month end.
       1400-CALCULATE-MATURITY.
           COMPUTE WS-TOTAL-MONTHS =
               WS-YEAR * 12 + (WS-MONTH - 1) + IN-TERM-MONTHS
           DIVIDE WS-TOTAL-MONTHS BY 12
               GIVING WS-MAT-YEAR REMAINDER WS-MAT-MONTH
           ADD 1 TO WS-MAT-MONTH
           MOVE WS-DAY TO WS-MAT-DAY
           EVALUATE WS-MAT-MONTH
               WHEN 1 WHEN 3 WHEN 5 WHEN 7 WHEN 8 WHEN 10 WHEN 12
                   MOVE 31 TO WS-MAX-DAY
               WHEN 4 WHEN 6 WHEN 9 WHEN 11
                   MOVE 30 TO WS-MAX-DAY
               WHEN 2
                   IF FUNCTION MOD(WS-MAT-YEAR, 400) = 0
                      OR (FUNCTION MOD(WS-MAT-YEAR, 4) = 0
                          AND FUNCTION MOD(WS-MAT-YEAR, 100) NOT = 0)
                       MOVE 29 TO WS-MAX-DAY
                   ELSE
                       MOVE 28 TO WS-MAX-DAY
                   END-IF
           END-EVALUATE
           IF WS-MAT-DAY > WS-MAX-DAY
               MOVE WS-MAX-DAY TO WS-MAT-DAY
           END-IF
           MOVE WS-MAT-YEAR TO WS-MAT-YYYY
           MOVE WS-MAT-MONTH TO WS-MAT-MM
           MOVE WS-MAT-DAY TO WS-MAT-DD
           MOVE WS-MATURITY-GROUP TO OUT-MATURITY.

      *> Rule R6 (INACTIVE): late penalty exists but is never invoked by
      *> the monthly batch path. It should be translated but is untested.
       1500-APPLY-LATE-PENALTY.
           COMPUTE WS-LATE-FEE ROUNDED = IN-PRINCIPAL * 2 / 100
           ADD WS-LATE-FEE TO WS-NET.
