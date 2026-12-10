public final class ReproTest {
    public static void main(String[] args) {
        if (Orders.total(100, 2) != 200) {
            throw new AssertionError("Orders.total(100, 2) must equal 200");
        }
        System.out.println("java reproduction passed");
    }
}
