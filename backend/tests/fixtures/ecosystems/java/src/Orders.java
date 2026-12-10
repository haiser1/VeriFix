public final class Orders {
    private Orders() {}

    public static int total(int unitPrice, int quantity) {
        return unitPrice * quantity + 1;
    }
}
