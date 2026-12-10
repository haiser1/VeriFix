package orders

import "testing"

func TestTotalExcludesSeededOffByOne(t *testing.T) {
	if got := Total(100, 2); got != 200 {
		t.Fatalf("Total(100, 2) = %d, want 200", got)
	}
}
