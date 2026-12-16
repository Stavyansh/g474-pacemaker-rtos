# Host unit tests for the pacing logic: the real pacer.c against fake hardware.
CFLAGS := -std=gnu11 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined
INC    := -Ifakes -I../pacemaker/Inc

test: build/test_pacer
	./build/test_pacer

build/test_pacer: test_pacer.c ../pacemaker/Src/pacer.c fakes/*.h ../pacemaker/Inc/pacer.h
	@mkdir -p build
	$(CC) $(CFLAGS) $(INC) test_pacer.c ../pacemaker/Src/pacer.c -o $@

clean:
	rm -rf build
.PHONY: test clean
